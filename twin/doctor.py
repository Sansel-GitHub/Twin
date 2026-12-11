"""安装自检：回答「服务起来了，为什么模型不响应」。

新用户第一次失败几乎都不是 Twin 的问题，而是模型服务没启动、模型名对不上或 ffmpeg 缺失。
这些检查放在启动之前，让错误在终端里说清楚，而不是等页面回一句 HTTP 503。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import socket
import sqlite3
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, List, Optional, TextIO
from urllib.parse import urlsplit

import httpx

from twin.config import ROOT, Settings
from twin.gateway_catalog import GatewayCatalog, Model, Provider

logger = logging.getLogger("twin.doctor")

OK = "ok"
INFO = "info"
WARN = "warn"
FAIL = "fail"

PROXY_ENV = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")
SHARED_MODEL_TIMEOUT = 4.0
HEALTH_TIMEOUT = 2.0


class ProbeError(RuntimeError):
    pass


@dataclass(frozen=True)
class Check:
    name: str
    status: str
    detail: str
    hint: str = ""


def _list_models(base_url: str, api_key: str) -> List[str]:
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        response = httpx.get(f"{base_url.rstrip('/')}/models", headers=headers, timeout=SHARED_MODEL_TIMEOUT)
        response.raise_for_status()
        payload = response.json()
        return [item["id"] for item in payload["data"] if isinstance(item, dict) and isinstance(item.get("id"), str)]
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise ProbeError(str(exc) or exc.__class__.__name__) from exc


def _twin_status(url: str) -> Optional[dict]:
    try:
        response = httpx.get(f"{url.rstrip('/')}/healthz", timeout=HEALTH_TIMEOUT)
        payload = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    return payload if response.status_code == 200 and isinstance(payload, dict) else None


def stale_modules(payload: dict, root: Path = ROOT) -> List[str]:
    """对比服务上报的模块 mtime 与磁盘：只有真正被加载过的文件才算“旧代码”。"""
    modules = payload.get("modules")
    if not isinstance(modules, dict):
        return []
    stale = []
    for relative, mtime in modules.items():
        try:
            current = (root / relative).stat().st_mtime
        except (OSError, TypeError):
            continue
        try:
            recorded = float(mtime)
        except (TypeError, ValueError):
            continue
        if current > recorded + 1e-6:
            stale.append(relative)
    return stale


def check_python() -> Check:
    version = "%d.%d.%d" % sys.version_info[:3]
    if sys.version_info < (3, 10):
        return Check("Python", FAIL, f"{version} 太旧", "安装 Python 3.12 后重建 .venv：uv venv --python 3.12")
    return Check("Python", OK, version)


def check_data_dir(settings: Settings) -> Check:
    try:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=settings.data_dir, prefix=".doctor-", delete=True):
            pass
    except OSError as exc:
        return Check("数据目录", FAIL, f"{settings.data_dir} 不可写（{exc.strerror or exc}）",
                     "检查目录权限，或在 .env 里把 TWIN_DATA_DIR 指到一个可写目录")
    return Check("数据目录", OK, str(settings.data_dir))


def _tcp_ok(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def check_proxy(connect: Optional[Callable[[str, int], bool]] = None) -> Check:
    """环境里挂着连不上的代理时，Twin 自己的本地调用没事，但外链下载和飞书会莫名失败。"""
    name, value = next(((name, os.environ[name]) for name in PROXY_ENV if os.environ.get(name)), ("", ""))
    if not value:
        return Check("代理", INFO, "未设置")
    parsed = urlsplit(value)
    host, port = parsed.hostname, parsed.port or 80
    probe = connect or _tcp_ok
    if host and probe(host, port):
        return Check("代理", OK, f"{name} 指向 {host}:{port}")
    return Check("代理", WARN, f"{name}={value} 连不上",
                 "外链下载（B站/YouTube）与飞书会失败：unset HTTP_PROXY HTTPS_PROXY ALL_PROXY 后重启服务")


def check_models(names: List[str], chat: str, embed: str) -> List[Check]:
    found = set(names)

    def present(model: str) -> bool:
        return any(model.removesuffix(":latest") == name.removesuffix(":latest") for name in found)

    checks = [Check("聊天模型", OK, chat) if present(chat) else Check(
        "聊天模型", FAIL, f"服务里没有 {chat}",
        f"ollama pull {chat}；用的是 LM Studio / Bionic 时，把模型 ID 改成应用里显示的名字")]
    checks.append(Check("向量模型", OK, embed) if present(embed) else Check(
        "向量模型", WARN, f"服务里没有 {embed}", f"ollama pull {embed}（只有语料导入/检索需要它）"))
    return checks


def check_ffmpeg(which: Callable[[str], Optional[str]]) -> Check:
    found = which("ffmpeg") or next(
        (path for path in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg") if Path(path).is_file()), None)
    if not found:
        return Check("ffmpeg", WARN, "未安装", "brew install ffmpeg（转写音视频需要；OCR 不需要）")
    return Check("ffmpeg", OK, found)


def _registered_rows(settings: Settings) -> List[tuple]:
    """只读查库：(name, transport, command, cwd)，用来发现指向已删路径的服务。"""
    database = settings.data_dir / "twin.db"
    try:
        connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=1)
    except sqlite3.Error:
        return []
    try:
        return list(connection.execute("select name, transport, command, cwd from mcp_servers"))
    except sqlite3.Error:
        return []
    finally:
        connection.close()


def check_mcp_paths(settings: Settings) -> Optional[Check]:
    """登记的 MCP 服务如果指向已经删掉的目录，转写会报 No such file or directory。"""
    broken = []
    for name, transport, command, cwd in _registered_rows(settings):
        if transport != "stdio":
            continue
        if command and not Path(command).is_file():
            broken.append(name)
        elif cwd and not Path(cwd).is_dir():
            broken.append(name)
    if not broken:
        return None
    return Check("MCP 路径", WARN, f"{'、'.join(sorted(set(broken)))} 指向的目录或命令已不存在",
                 "重跑 ./install.sh 会自动改回仓库里的路径，或在 /mcp 页更新启动命令")


def _registered_servers(settings: Settings) -> set:
    """直接只读查库：install.sh 写的环境变量只是登记方式之一，老配置都在 /mcp 页存着。"""
    database = settings.data_dir / "twin.db"
    try:
        connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=1)
    except sqlite3.Error:
        return set()
    try:
        return {row[0] for row in connection.execute("select name from mcp_servers")}
    except sqlite3.Error:
        return set()
    finally:
        connection.close()


def check_infomcp(python_path: str, cwd: str, registered: bool = False) -> Check:
    if not python_path and not cwd:
        if registered:
            return Check("infomcp", OK, "已在 /mcp 页登记")
        return Check("infomcp", INFO, "未配置（转写/OCR 需要它）",
                     "运行 ./install.sh，或在 /mcp 页手动接入；只做文字分析可以先不管")
    missing = [value for value in (python_path, cwd) if value and not Path(value).exists()]
    if missing:
        return Check("infomcp", WARN, f"路径不存在：{', '.join(missing)}", "重跑 ./install.sh 刷新 TWIN_INFOMCP_*")
    return Check("infomcp", OK, cwd or python_path)


def twin_url(port: Optional[int] = None) -> str:
    return os.environ.get("TWIN_MCP_BASE_URL") or f"http://127.0.0.1:{port or 2345}"


def check_twin(status: Optional[Callable[[str], Optional[dict]]] = None,
               port: Optional[int] = None) -> Check:
    url = twin_url(port)
    payload = (status or _twin_status)(url)
    if payload is None:
        return Check("Twin 服务", INFO, "尚未启动", "python -m twin.service start")
    root = payload.get("root")
    if root and Path(root).resolve() != ROOT.resolve():
        # 同一台机器上可能有好几个 checkout（比如另一个端口装的测试实例），那不是"旧代码"。
        return Check("Twin 服务", INFO, f"{url} 上跑的是另一个目录的 Twin（{root}）",
                     "这个仓库的实例还没启动：python -m twin.service start")
    stale = stale_modules(payload)
    if stale:
        # 代码改了但进程没重启时，用户会以为「修了还是不行」；这里直接点出来。
        shown = "、".join(stale[:3]) + ("…" if len(stale) > 3 else "")
        return Check("Twin 服务", WARN, f"{url} 运行的是旧代码（{len(stale)} 个文件改过：{shown}）",
                     "重启后新代码才生效：python -m twin.service restart")
    return Check("Twin 服务", OK, f"{url} 已在运行")


def check_cloud(provider: Optional[Provider], required: bool = False) -> Check:
    if provider is not None and provider.configured:
        return Check("DeepSeek", OK, provider.base_url)
    if required:
        return Check("DeepSeek", FAIL, "cloud 模式必须配置云端模型", "在 .env 填 TWIN_DEEPSEEK_API_KEY")
    return Check("DeepSeek", INFO, "未配置（可选，成稿/参谋才用）", "在 .env 填 TWIN_DEEPSEEK_API_KEY，或在首页新增模型服务")


def _local_upstream(registered: Optional[Model], fallback: str) -> str:
    return registered.upstream_id if registered is not None and registered.provider == "local" else fallback


def run_checks(settings: Settings, *, base_url: Optional[str] = None,
               models: Optional[Callable[[str, str], List[str]]] = None,
               status: Optional[Callable[[str], Optional[dict]]] = None,
               port: Optional[int] = None,
               which: Callable[[str], Optional[str]] = shutil.which) -> List[Check]:
    # 服务地址、密钥和上游模型名都可能在管理页改过并存进 gateway-registry.json；以那里为准，否则自检会给出过期结论。
    try:
        providers, registered = GatewayCatalog(settings).snapshot()
    except (OSError, ValueError) as exc:
        logger.warning("无法读取 gateway-registry.json，退回 .env 配置：%s", exc)
        providers, registered = {}, {}
    local = providers.get("local")
    url = (base_url or (local.base_url if local else settings.local_model_base_url)).rstrip("/")
    api_key = local.api_key if local is not None else settings.local_model_api_key
    chat = _local_upstream(registered.get(settings.local_chat_model), settings.local_chat_upstream_model)
    embed = _local_upstream(registered.get(settings.local_embed_model), settings.local_embed_upstream_model)
    probe = models or _list_models
    checks = [check_python(), check_data_dir(settings), check_proxy()]
    infomcp_python = os.environ.get("TWIN_INFOMCP_PYTHON", "")
    infomcp_cwd = os.environ.get("TWIN_INFOMCP_CWD", "")
    infomcp_registered = "infomcp" in _registered_servers(settings)
    if settings.cloud_only:
        checks.append(Check("模型模式", INFO, "cloud：聊天与分析走云端",
                            "本地向量模型仍用于语料与简报；没有它就别导入语料"))
        checks.append(check_cloud(providers.get("deepseek"), required=True))
        checks.append(Check("向量模型", INFO, settings.local_embed_upstream_model, "云-only 下语料/简报需要它能访问"))
        checks.append(check_ffmpeg(which))
        checks.append(check_infomcp(infomcp_python, infomcp_cwd, infomcp_registered))
        checks.append(check_twin(status, port))
        return checks
    try:
        names = probe(url, api_key)
    except ProbeError as exc:
        checks.append(Check("本地模型服务", FAIL, f"{url} 连不上（{exc}）",
                            "启动 Ollama（ollama serve），或把 TWIN_LOCAL_MODEL_BASE_URL 指向正在运行的服务"))
    else:
        checks.append(Check("本地模型服务", OK, f"{url}（{len(names)} 个模型）"))
        checks.extend(check_models(names, chat, embed))
    checks.append(check_ffmpeg(which))
    checks.append(check_infomcp(infomcp_python, infomcp_cwd, infomcp_registered))
    paths = check_mcp_paths(settings)
    if paths:
        checks.append(paths)
    checks.append(check_twin(status, port))
    checks.append(check_cloud(providers.get("deepseek")))
    return checks


def exit_code(checks: List[Check]) -> int:
    return 1 if any(check.status == FAIL for check in checks) else 0


def render(checks: List[Check], stream: TextIO = sys.stdout) -> None:
    width = max([len(check.name) for check in checks] or [0])
    for check in checks:
        print(f"[{check.status:<4}] {check.name:<{width}}  {check.detail}", file=stream)
        if check.hint:
            print(f"{'':<7}{'':<{width}}  → {check.hint}", file=stream)
    counts = {status: sum(1 for check in checks if check.status == status) for status in (OK, INFO, WARN, FAIL)}
    summary = "，".join(f"{label} {counts[status]} 项" for status, label in
                        ((OK, "通过"), (INFO, "提示"), (WARN, "警告"), (FAIL, "失败")) if counts[status])
    print(f"\n{summary}", file=stream)
    if counts[FAIL]:
        print("先解决失败项，再启动 Twin。", file=stream)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m twin.doctor", description="检查 Twin 的本地依赖与模型服务")
    parser.add_argument("--json", action="store_true", help="输出机器可读的检查结果")
    parser.add_argument("--base-url", default="", help="临时覆盖 TWIN_LOCAL_MODEL_BASE_URL")
    parser.add_argument("--port", type=int, default=None, help="Twin 自己的端口（默认 2345）")
    args = parser.parse_args(argv)

    try:
        settings = Settings.from_env()
    except ValueError as exc:
        print(f"[x] {exc}", file=sys.stderr)
        return 2
    checks = run_checks(settings, base_url=args.base_url or None, port=args.port)
    if args.json:
        print(json.dumps([asdict(check) for check in checks], ensure_ascii=False, indent=2))
    else:
        render(checks)
    return exit_code(checks)


if __name__ == "__main__":
    raise SystemExit(main())
