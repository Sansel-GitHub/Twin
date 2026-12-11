"""本机服务进程管理。

从工具会话或终端里用 `nohup ... &` 起的进程，会跟着会话的进程组一起被回收；
这里用独立会话启动（start_new_session），并额外提供 launchd 的安装/卸载。
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Optional

import httpx

from twin.config import ROOT

PID_FILE = ROOT / "logs" / "twin.pid"
LOG_FILE = ROOT / "logs" / "twin.log"
PLIST_PATH = Path.home() / "Library" / "LaunchAgents" / "ai.twin.server.plist"
LABEL = "ai.twin.server"
HEALTH_TIMEOUT = 30.0


def read_pid(path: Path = PID_FILE) -> Optional[int]:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def health_ok(port: int, timeout: float = 1.0) -> bool:
    try:
        response = httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=timeout)
        return response.status_code == 200
    except httpx.HTTPError:
        return False


def wait_healthy(port: int, timeout: float = HEALTH_TIMEOUT) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if health_ok(port):
            return True
        time.sleep(0.5)
    return False


def tail(path: Path = LOG_FILE, lines: int = 12) -> str:
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
    except OSError:
        return ""


def start(port: int = 2345) -> int:
    if health_ok(port):
        print(f"Twin 已经在 http://127.0.0.1:{port} 运行")
        return 0
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with LOG_FILE.open("ab") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "twin.main:app",
             "--host", "127.0.0.1", "--port", str(port)],
            cwd=str(ROOT), stdout=log, stderr=log, start_new_session=True,
        )
    PID_FILE.write_text(str(process.pid), encoding="utf-8")
    if not wait_healthy(port):
        print(f"Twin 没起来（pid {process.pid}，端口 {port}）。日志末尾：\n{tail()}", file=sys.stderr)
        return 1
    print(f"Twin 已启动：http://127.0.0.1:{port}（pid {process.pid}，日志 {LOG_FILE}）")
    return 0


def stop(port: int = 2345) -> int:
    pid = read_pid()
    if pid is None or not alive(pid):
        PID_FILE.unlink(missing_ok=True)
        if health_ok(port):
            print("端口上还有 Twin 在跑，但不是本脚本启动的；用 lsof -ti tcp:%d | xargs kill 处理" % port,
                  file=sys.stderr)
            return 1
        print("Twin 没有在运行")
        return 0
    os.kill(pid, signal.SIGTERM)
    for _ in range(20):
        if not alive(pid):
            PID_FILE.unlink(missing_ok=True)
            print(f"已停止（pid {pid}）")
            return 0
        time.sleep(0.25)
    os.kill(pid, signal.SIGKILL)
    PID_FILE.unlink(missing_ok=True)
    print(f"进程没响应 SIGTERM，已强制结束（pid {pid}）")
    return 0


def restart(port: int = 2345) -> int:
    stop(port)
    return start(port)


def status(port: int = 2345) -> int:
    pid = read_pid()
    running = health_ok(port)
    if running:
        owner = f"pid {pid}" if pid is not None and alive(pid) else "由 launchd 或别的进程托管"
        print(f"运行中：http://127.0.0.1:{port}（{owner}）")
        return 0
    print(f"没有响应：http://127.0.0.1:{port}")
    return 1


def render_launchd(port: int = 2345) -> str:
    arguments = [
        str(Path(sys.executable).resolve()), "-m", "uvicorn", "twin.main:app",
        "--host", "127.0.0.1", "--port", str(port),
    ]
    items = "".join(f"    <string>{value}</string>\n" for value in arguments)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key>
  <array>
{items}  </array>
  <key>WorkingDirectory</key><string>{ROOT}</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>{LOG_FILE}</string>
  <key>StandardErrorPath</key><string>{LOG_FILE}</string>
</dict></plist>
"""


def install_launchd(port: int = 2345) -> int:
    if sys.platform != "darwin":
        print("launchd 只在 macOS 上可用", file=sys.stderr)
        return 1
    PLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    PLIST_PATH.write_text(render_launchd(port), encoding="utf-8")
    result = subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(PLIST_PATH)],
                            capture_output=True, text=True)
    if result.returncode != 0:
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}", str(PLIST_PATH)],
                       capture_output=True, text=True)
        result = subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(PLIST_PATH)],
                                capture_output=True, text=True)
    if result.returncode != 0:
        print("launchctl 注册失败（在 agent/CI 这类非登录会话里常见，报 5: Input/output error）。\n"
              "请在你自己的终端里执行一次：\n"
              f"  launchctl bootstrap gui/$(id -u) {PLIST_PATH}\n"
              f"  curl -s http://127.0.0.1:{port}/healthz", file=sys.stderr)
        return 1
    if not wait_healthy(port):
        print(f"已注册 {LABEL}，但端口 {port} 还没响应。看 {LOG_FILE}", file=sys.stderr)
        return 1
    print(f"已注册并启动 {LABEL}（开机自启、崩溃自动重启），日志 {LOG_FILE}")
    return 0


def uninstall_launchd() -> int:
    if sys.platform != "darwin":
        print("launchd 只在 macOS 上可用", file=sys.stderr)
        return 1
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}", str(PLIST_PATH)],
                   capture_output=True, text=True)
    PLIST_PATH.unlink(missing_ok=True)
    print(f"已卸载 {LABEL}，{PLIST_PATH} 已删除")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m twin.service", description="Twin 本机服务管理")
    parser.add_argument("command", choices=("start", "stop", "restart", "status", "install", "uninstall"))
    parser.add_argument("--port", type=int, default=2345)
    args = parser.parse_args(argv)
    if args.command == "start":
        return start(args.port)
    if args.command == "stop":
        return stop(args.port)
    if args.command == "restart":
        return restart(args.port)
    if args.command == "status":
        return status(args.port)
    if args.command == "install":
        return install_launchd(args.port)
    return uninstall_launchd()


if __name__ == "__main__":
    raise SystemExit(main())
