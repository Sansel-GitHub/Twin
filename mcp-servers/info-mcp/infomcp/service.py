"""统一服务层：submit / wait / result / process / list / cancel。MCP、HTTP、CLI 共用。"""

import json
import logging
import time
from pathlib import Path

from . import config
from .jobs import JobStore, WorkerPool, TERMINAL
from .engine import audio, asr_router, ocr, download, translate

log = logging.getLogger("infomcp.service")


class Cancelled(Exception):
    pass


def determine_kind(input_: str) -> str:
    s = input_.strip()
    if s.startswith(("http://", "https://")) or "://" in s:
        return "url"
    ext = Path(s).suffix.lower()
    if ext in config.IMAGE_EXTS:
        return "image"
    if ext in config.AUDIO_EXTS:
        return "audio"
    if ext in config.VIDEO_EXTS:
        return "video"
    return "auto"


class Service:
    def __init__(self):
        self.store = JobStore()
        self.pool = WorkerPool(self.store, self._execute, config.MAX_WORKERS)
        self.pool.recover()  # 启动 worker 并恢复未完成任务

    # ---- 对外 API ----
    def submit(self, input_, kind="auto", language="auto", cookies=None, translate_=False) -> str:
        if kind in (None, "", "auto"):
            kind = determine_kind(input_)
        opts = {"cookies": cookies, "translate": bool(translate_)}
        jid = self.store.create(kind, input_, language, opts)
        self.pool.enqueue(jid)  # 关键：入队，worker 才会真正执行
        return jid

    def wait(self, jid, timeout=120) -> dict:
        deadline = time.time() + max(0, timeout)
        while True:
            job = self.store.get(jid)
            if not job:
                return {"task_id": jid, "state": "missing", "error": "task not found"}
            if job["state"] in TERMINAL:
                return self._snapshot(job)
            if time.time() >= deadline:
                return self._snapshot(job)
            time.sleep(0.4)

    def result(self, jid) -> dict:
        job = self.store.get(jid)
        if not job:
            return {"task_id": jid, "state": "missing", "error": "task not found"}
        snap = self._snapshot(job)
        meta = self._meta(job)
        if job["state"] == "done" and job["text_path"] and Path(job["text_path"]).exists():
            snap["text"] = Path(job["text_path"]).read_text(encoding="utf-8")
        tp = meta.get("translation_path")
        if tp and Path(tp).exists():
            snap["translation"] = Path(tp).read_text(encoding="utf-8")
        return snap

    def process(self, input_, kind="auto", language="auto", cookies=None, translate_=False,
                max_wait=55) -> dict:
        jid = self.submit(input_, kind, language, cookies, translate_)
        snap = self.wait(jid, timeout=max_wait)
        if snap.get("state") == "done":
            return self.result(jid)
        snap["task_id"] = jid
        snap["hint"] = "仍在处理，调用 wait(task_id) 查询进度/结果"
        return snap

    def list(self, limit=50):
        return [self._snapshot(j) for j in self.store.list(limit)]

    def cancel(self, jid) -> dict:
        job = self.store.get(jid)
        if not job:
            return {"task_id": jid, "state": "missing", "error": "task not found"}
        if job["state"] in ("queued", "running"):
            self.store.update(jid, state="cancelled", finished=time.time())
        return self._snapshot(self.store.get(jid))

    # ---- 内部 ----
    @staticmethod
    def _meta(job) -> dict:
        try:
            return json.loads(job.get("meta") or "{}")
        except Exception:
            return {}

    def _snapshot(self, job) -> dict:
        meta = self._meta(job)
        return {
            "task_id": job["id"],
            "state": job["state"],
            "kind": job["kind"],
            "input": job["input"],
            "progress": round(job.get("progress") or 0.0, 3),
            "source": job.get("source"),
            "language": meta.get("language"),
            "text_path": job.get("text_path"),
            "char_count": meta.get("char_count"),
            "duration_sec": meta.get("duration_sec"),
            "segments": meta.get("segments"),
            "translated": bool(meta.get("translated")),
            "translation_path": meta.get("translation_path"),
            "error": job.get("error"),
            "created": job.get("created"),
            "finished": job.get("finished"),
        }

    def _execute(self, store: JobStore, job: dict):
        jid = job["id"]
        kind = job["kind"]
        inp = job["input"]
        lang = job["language"] or "auto"
        opts = json.loads(job.get("options") or "{}")
        cookies = opts.get("cookies")
        want_translate = bool(opts.get("translate"))

        store.update(jid, state="running", started=time.time(), progress=0.0)

        stem = "url" if kind == "url" else Path(inp).stem
        out_dir = config.OUT_DIR / f"{jid}_{stem[:40]}"
        out_dir.mkdir(parents=True, exist_ok=True)
        work = config.WORK_DIR / jid
        work.mkdir(parents=True, exist_ok=True)

        def prog(frac, msg=""):
            cur = store.get(jid)
            if cur and cur["state"] == "cancelled":
                raise Cancelled()
            store.set_progress(jid, frac)

        try:
            segments_detail = []
            if kind == "image":
                res = ocr.ocr_image(inp)
                text = res["text"]
                source = "ocr"
                meta = {"char_count": len(text), "lines": res["line_count"], "language": ""}
            elif kind == "url":
                plat = download.platform_of(inp)
                sub = None
                if plat in ("bilibili", "youtube"):
                    sub = download.try_subtitles(inp, work, cookies)
                if sub:
                    text = sub
                    source = "cc_subtitle"
                    meta = {"char_count": len(text), "platform": plat, "language": ""}
                else:
                    media, _info = download.download_audio(inp, work, cookies)
                    wav = work / "audio16k.wav"
                    audio.extract_wav(media, wav)
                    r = asr_router.transcribe(wav, lang, progress=prog)
                    text = r["text"]
                    source = "asr"
                    segments_detail = r.get("segments") or []
                    meta = {"char_count": len(text), "duration_sec": r["duration_sec"],
                            "segments": r["segment_count"], "platform": plat,
                            "language": r["language"], "emotion": r["emotion"], "event": r["event"]}
            else:  # audio / video / auto
                src = Path(inp)
                if not src.exists():
                    raise RuntimeError(f"文件不存在: {inp}")
                wav = work / "audio16k.wav"
                audio.extract_wav(src, wav)
                r = asr_router.transcribe(wav, lang, progress=prog)
                text = r["text"]
                source = "asr"
                segments_detail = r.get("segments") or []
                meta = {"char_count": len(text), "duration_sec": r["duration_sec"],
                        "segments": r["segment_count"], "language": r["language"],
                        "emotion": r["emotion"], "event": r["event"]}

            # 可选：非中文时翻译成中文
            translation = None
            if want_translate:
                try:
                    def tprog(frac, msg=""):
                        cur = store.get(jid)
                        if cur and cur["state"] == "cancelled":
                            raise Cancelled()
                        store.set_progress(jid, 0.9 + 0.1 * frac)
                    translation = translate.translate_text(
                        text, src=meta.get("language") or "", dst="zh", progress=tprog)
                    if translation and translation.strip() and translation.strip() != (text or "").strip():
                        (out_dir / "translation.zh.txt").write_text(translation + "\n", encoding="utf-8")
                        meta["translated"] = True
                        meta["translation_path"] = str(out_dir / "translation.zh.txt")
                    else:
                        meta["translated"] = False
                except Cancelled:
                    raise
                except Exception as exc:
                    meta["translate_error"] = str(exc)
                    log.warning("翻译失败 %s: %s", jid, exc)

            (out_dir / "transcript.txt").write_text(text + "\n" if text else "", encoding="utf-8")
            # 分段（含起止秒）与逐字稿放一起，供下游工具（如 Twin 的带时间戳逐字稿）直接读取
            if segments_detail:
                (out_dir / "segments.json").write_text(
                    json.dumps(segments_detail, ensure_ascii=False), encoding="utf-8")
            payload = {"input": inp, "kind": kind, "source": source, "text": text}
            if translation:
                payload["translation"] = translation
            payload.update(meta)
            (out_dir / "result.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

            store.update(jid, state="done", finished=time.time(), progress=1.0,
                         text_path=str(out_dir / "transcript.txt"), source=source,
                         out_dir=str(out_dir), meta=json.dumps(meta, ensure_ascii=False))
        except Cancelled:
            store.update(jid, state="cancelled", finished=time.time())
        except Exception as exc:
            log.exception("任务失败 %s", jid)
            store.update(jid, state="error", error=str(exc), finished=time.time())
        finally:
            try:
                for f in work.glob("*"):
                    if f.is_file():
                        f.unlink()
                work.rmdir()
            except Exception:
                pass


_service = None


def get_service() -> Service:
    global _service
    if _service is None:
        _service = Service()
    return _service
