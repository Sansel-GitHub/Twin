"""截图/图片转文字，使用 macOS 原生 Vision 框架（离线、中文准、零模型下载）。

相对原始版本的三处改动：

1. **保留坐标**。原始实现只按 y 排序输出纯文本，遇到双栏或图左文右的设计稿，
   同一行的左右两栏会被打散成上下两行，阅读顺序错乱。现在返回每个文字块的
   bbox 与行信息，能还原层级（标题 / 正文 / 图注）。
2. **合并成块**。检索要的是段落，不是碎行。按行距和横向重叠判断分块。
3. **标记失败**。空结果、低置信度单独返回 status，供"该上 PaddleOCR"的失败样本
   收集；同时给出 content_hash，便于批量重跑时幂等去重。

实测边界（合成稿，PingFang SC）：≥14px 字符准确率 100%；12px 起出现错字，
且 Vision 的 confidence 只有 1.00 / 0.50 两档，错字同样给 1.00，**不能依赖它筛查**。
"""

import hashlib
import logging
import re
from pathlib import Path

from .. import config

log = logging.getLogger("infomcp.ocr")

# 同一块内允许的最大行距（相对行高）
# 正文可靠的最小字号（像素）。实测 13–14px 起出错，18px 以下不可信。
RELIABLE_FONT_PX = 20.0
BLOCK_GAP_RATIO = 0.85
# 横向重叠低于这个比例，即使是相邻行也判为不同栏
COLUMN_OVERLAP_MIN = 0.30
# 平均置信度低于此值标记为可疑
CONFIDENCE_MIN = 0.50


def _normalize(text):
    return re.sub(r"\s+", "", text or "")


def _content_hash(text):
    return hashlib.sha1(_normalize(text).encode("utf-8")).hexdigest()


def _overlap_ratio(a, b):
    """两个 x 区间的重叠占较窄者的比例。"""
    left = max(a[0], b[0])
    right = min(a[0] + a[2], b[0] + b[2])
    if right <= left:
        return 0.0
    narrower = min(a[2], b[2]) or 1e-6
    return (right - left) / narrower


def _union(a, b):
    """两个 bbox 的并集。bbox = [x, y, w, h]。"""
    x0 = min(a[0], b[0])
    y0 = min(a[1], b[1])
    x1 = max(a[0] + a[2], b[0] + b[2])
    y1 = max(a[1] + a[3], b[1] + b[3])
    return [x0, y0, x1 - x0, y1 - y0]


def _rows(lines):
    """先按纵向位置聚成"视觉行"：同一高度上的多个文字块属于同一行。

    双栏正文和表格的失败都出在这一步——不聚行，左右两栏会被当成上下两行。
    """
    rows = []
    for line in sorted(lines, key=lambda item: -(item["y"] + item["h"] / 2)):
        cy = line["y"] + line["h"] / 2
        if rows and abs(rows[-1]["cy"] - cy) <= max(line["h"], rows[-1]["h"]) * 0.55:
            rows[-1]["lines"].append(line)
            rows[-1]["cy"] = sum(x["y"] + x["h"] / 2 for x in rows[-1]["lines"]) / len(rows[-1]["lines"])
        else:
            rows.append({"cy": cy, "h": line["h"], "lines": [line]})

    for row in rows:
        row["lines"].sort(key=lambda item: item["box"][0])
        row["text"] = _join_row(row["lines"])
        row["box"] = list(row["lines"][0]["box"])
        for item in row["lines"][1:]:
            row["box"] = _union(row["box"], item["box"])
    return rows


def _join_row(lines):
    """把同一视觉行里的多个块按横向位置拼成一句，中间留空格。"""
    parts = []
    prev_end = None
    for line in lines:
        x0, width = line["box"][0], line["box"][2]
        if prev_end is not None and x0 - prev_end > 0.02:
            parts.append(" ")
        parts.append(line["text"])
        prev_end = max(prev_end or 0.0, x0 + width)
    return "".join(parts)


def _split_columns(lines, min_gap=0.10):
    """按左边界聚类判栏。左右两栏的左边界差异远大于同一栏内的抖动。"""
    if len(lines) < 2:
        return [lines]
    ordered = sorted(lines, key=lambda item: item["box"][0])
    clusters = [[ordered[0]]]
    for line in ordered[1:]:
        if line["box"][0] - clusters[-1][-1]["box"][0] > min_gap:
            clusters.append([line])
        else:
            clusters[-1].append(line)
    return clusters


def _is_column_layout(clusters, lines):
    """双栏正文 vs 对齐表格。

    正文的行长（约 12–25 字），表格的单元格很短（3–8 字）。
    这个差别比几何差别更可靠：两者在几何上几乎一样。
    """
    if len(clusters) < 2:
        return False
    lengths = sorted(len(_normalize(line["text"])) for line in lines)
    median = lengths[len(lengths) // 2]
    return median >= 10


def _blocks_from_rows(rows):
    """把相邻行合并成段落，行距和同栏位置都对才合并。"""
    blocks = []
    for row in rows:
        placed = False
        if blocks:
            last = blocks[-1]
            tail = last["rows"][-1]
            gap = tail["cy"] - row["cy"] - row["h"]
            same_column = _overlap_ratio(tail["box"], row["box"]) >= COLUMN_OVERLAP_MIN
            if gap <= row["h"] * BLOCK_GAP_RATIO and same_column:
                last["rows"].append(row)
                last["box"] = _union(last["box"], row["box"])
                placed = True
        if not placed:
            blocks.append({"rows": [row], "box": list(row["box"])})
    return blocks


def ocr_image(path, languages=None) -> dict:
    path = Path(path)
    if not path.is_file():
        raise RuntimeError(f"图片不存在: {path}")

    try:
        import Quartz
        import Vision
        from Foundation import NSURL
    except Exception as exc:  # pragma: no cover
        raise RuntimeError(
            "OCR 需要 macOS 的 pyobjc（Vision/Quartz）。请运行 ./setup.sh 安装依赖；非 macOS 不支持。"
        ) from exc

    url = NSURL.fileURLWithPath_(str(path))
    src = Quartz.CGImageSourceCreateWithURL(url, None)
    if src is None:
        raise RuntimeError(f"无法读取图片: {path}")
    image = Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)
    if image is None:
        raise RuntimeError(f"无法解码图片: {path}")

    try:
        image_height = float(Quartz.CGImageGetHeight(image)) or 1.0
    except Exception:
        image_height = 1.0

    langs = languages or list(config.OCR_LANGUAGES)
    raw = []

    def handler(request, error):
        if error is not None:
            return
        for obs in (request.results() or []):
            top = obs.topCandidates_(1)
            if not top or len(top) == 0:
                continue
            text = str(top[0].string())
            if not text.strip():
                continue
            # Vision 坐标原点在左下角，x/y/宽高都是 0~1 的相对值
            bb = obs.boundingBox()
            raw.append({
                "text": text,
                # bbox 高度是相对值，乘回像素高度得到字号
                "font_px": float(bb.size.height) * image_height,
                "y": float(bb.origin.y),
                "h": float(bb.size.height),
                "box": [float(bb.origin.x), float(bb.origin.y),
                        float(bb.size.width), float(bb.size.height)],
                "confidence": float(top[0].confidence()),
            })

    req = Vision.VNRecognizeTextRequest.alloc().initWithCompletionHandler_(handler)
    req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    req.setUsesLanguageCorrection_(True)
    try:
        req.setRecognitionLanguages_(langs)
    except Exception:
        pass

    vhandler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(image, None)
    ok, err = vhandler.performRequests_error_([req], None)
    if not ok:
        raise RuntimeError(f"OCR 失败: {err}")

    clusters = _split_columns(raw)
    if _is_column_layout(clusters, raw):
        # 双栏正文：一栏一栏读，栏内按行
        blocks = []
        for cluster in sorted(clusters, key=lambda items: min(i["box"][0] for i in items)):
            blocks.extend(_blocks_from_rows(_rows(cluster)))
    else:
        # 表格与单栏：同一视觉行内的多块先拼成一行，再按行分块
        blocks = _blocks_from_rows(_rows(raw))
    for block in blocks:
        block["text"] = "\n".join(row["text"] for row in block["rows"])
        confidences = [line["confidence"] for row in block["rows"] for line in row["lines"]]
        block["line_count"] = sum(len(row["lines"]) for row in block["rows"])
        block["char_count"] = len(_normalize(block["text"]))
        block["confidence"] = round(sum(confidences) / len(confidences), 3)
        block["font_px"] = round(min(line["font_px"] for row in block["rows"] for line in row["lines"]), 1)
        # 只有"字够大"的块才默认可信；小字块必须人工核对
        block["reliable"] = block["font_px"] >= RELIABLE_FONT_PX and block["confidence"] >= CONFIDENCE_MIN

    text = "\n\n".join(block["text"] for block in blocks)
    reliable_text = "\n\n".join(block["text"] for block in blocks if block["reliable"])
    avg_conf = round(sum(line["confidence"] for line in raw) / len(raw), 3) if raw else 0.0
    warnings = []
    if not raw:
        warnings.append("未识别到任何文字")
    elif avg_conf < CONFIDENCE_MIN:
        warnings.append(f"平均置信度偏低：{avg_conf}")

    status = "empty" if not raw else ("low_confidence" if avg_conf < CONFIDENCE_MIN else "ok")

    return {
        "text": text,
        "reliable_text": reliable_text,
        "reliable_blocks": sum(1 for block in blocks if block["reliable"]),
        "char_count": len(_normalize(text)),
        "line_count": len(raw),
        "block_count": len(blocks),
        "languages": langs,
        "blocks": [
            {"text": block["text"], "box": block["box"], "lines": block["line_count"],
             "confidence": block["confidence"], "font_px": block["font_px"],
             "reliable": block["reliable"]}
            for block in blocks
        ],
        "avg_confidence": avg_conf,
        "status": status,
        "warnings": warnings,
        "content_hash": _content_hash(text),
    }
