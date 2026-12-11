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
PORT_FILE = ROOT / "logs" / "twin.port"
DEFAULT_PORT = 2345
LOG_FILE = ROOT / "logs" / "twin.log"
PLIST_PATH = Path.home() / "Library" / "LaunchAgents" / "ai.twin.server.plist"
LABEL = "ai.twin.server"
HEALTH_TIMEOUT = 30.0


def read_pid(path: Path = PID_FILE) -> Optional[int]:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def read_port(default: int = DEFAULT_PORT) -> int:
    """记住上次实际用的端口：一台机器上可能装着好几个 checkout，默认 2345 会互相踩。"""
    try:
        return int(PORT_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return default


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


def launchd_loaded() -> bool:
    """launchd 里是否注册着本服务。注册着就由它托管，手动再起一个会抢端口。"""
    if sys.platform != "darwin":
        return False
    result = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{LABEL}"],
                            capture_output=True, text=True)
    return result.returncode == 0


def _cmdline(pid: int) -> str:
    result = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True)
    return result.stdout


def port_pids(port: int) -> List[int]:
    """正在监听这个端口的进程。"""
    result = subprocess.run(["lsof", "-nP", "-tiTCP:%d" % port, "-sTCP:LISTEN"],
                            capture_output=True, text=True)
    return [int(line) for line in result.stdout.split() if line.isdigit()]


def twin_pids(port: int) -> List[int]:
    """端口上的 Twin 进程，包括上次重启没清干净、自己不知道的那一个。"""
    return [pid for pid in port_pids(port) if "twin.main:app" in _cmdline(pid)]


def _cwd(pid: int) -> Optional[Path]:
    result = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
                            capture_output=True, text=True)
    for line in result.stdout.splitlines():
        if line.startswith("n"):
            return Path(line[1:])
    return None


def feishu_pids(root: Optional[Path] = None) -> List[int]:
    """属于这个 checkout 的飞书进程（监督进程和它的连接子进程）。

    它们占着 data/.feishu-supervisor.lock：上一个 Twin 没清理干净时，
    新拉起的监督进程会直接退出，飞书消息继续交给几天前的旧进程处理，
    改完的代码永远不生效。所以 stop 要把它们一起收掉。
    """
    target = (root or ROOT).resolve()
    listing = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout
    pids = []
    for line in listing.splitlines():
        parts = line.split(None, 1)
        if len(parts) != 2 or not parts[0].isdigit():
            continue
        pid, command = int(parts[0]), parts[1]
        if "twin.feishu" not in command or pid == os.getpid():
            continue
        if _cwd(pid) == target:
            pids.append(pid)
    return pids


def terminate(pid: int) -> bool:
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return False
    for _ in range(20):
        if not alive(pid):
            return True
        time.sleep(0.25)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return True
    return True


def remember_port(port: int) -> None:
    PORT_FILE.parent.mkdir(parents=True, exist_ok=True)
    PORT_FILE.write_text(str(port), encoding="utf-8")


def start(port: int = DEFAULT_PORT) -> int:
    if launchd_loaded():
        if health_ok(port):
            remember_port(port)
            print(f"Twin 由 launchd（{LABEL}）托管，已经在 http://127.0.0.1:{port} 运行")
            return 0
        print(f"launchd 里有 {LABEL}，它会自己把 Twin 拉起来；要改成手动管理先跑 "
              "python -m twin.service uninstall", file=sys.stderr)
        return 1
    if health_ok(port):
        # 认下来的实例也要记端口：否则下一次 restart 会回到默认 2345 去踩别人。
        remember_port(port)
        print(f"Twin 已经在 http://127.0.0.1:{port} 运行")
        return 0
    occupied = port_pids(port)
    if occupied:
        print(f"端口 {port} 被 pid {', '.join(map(str, occupied))} 占着，不是 Twin 也能是别的程序。"
              f"先确认：lsof -nP -iTCP:{port} -sTCP:LISTEN", file=sys.stderr)
        return 1
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with LOG_FILE.open("ab") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "twin.main:app",
             "--host", "127.0.0.1", "--port", str(port)],
            cwd=str(ROOT), stdout=log, stderr=log, start_new_session=True,
        )
    PID_FILE.write_text(str(process.pid), encoding="utf-8")
    remember_port(port)
    if not wait_healthy(port):
        print(f"Twin 没起来（pid {process.pid}，端口 {port}）。日志末尾：\n{tail()}", file=sys.stderr)
        return 1
    print(f"Twin 已启动：http://127.0.0.1:{port}（pid {process.pid}，日志 {LOG_FILE}）")
    return 0


def stop(port: int = DEFAULT_PORT) -> int:
    actions = []
    if launchd_loaded():
        # 只杀进程不摘 launchd，它会立刻把进程拉回来，看起来像"停不掉"。
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"],
                       capture_output=True, text=True)
        actions.append(f"已从 launchd 摘掉 {LABEL}")
    pid = read_pid()
    if pid is not None and alive(pid):
        terminate(pid)
        actions.append(f"已停止本脚本启动的进程（pid {pid}）")
    PID_FILE.unlink(missing_ok=True)
    PORT_FILE.unlink(missing_ok=True)
    for leftover in twin_pids(port):
        terminate(leftover)
        actions.append(f"已停止端口上遗留的 Twin 进程（pid {leftover}）")
    for supervisor in feishu_pids():
        terminate(supervisor)
        actions.append(f"已停止飞书连接进程（pid {supervisor}）")
    if not actions:
        print("Twin 没有在运行")
        return 0
    for action in actions:
        print(action)
    return 0


def restart(port: Optional[int] = None) -> int:
    target = port or read_port()
    stop(target)
    return start(target)


def status(port: int = DEFAULT_PORT) -> int:
    pid = read_pid()
    running = health_ok(port)
    if running:
        if launchd_loaded():
            owner = f"launchd {LABEL}"
        elif pid is not None and alive(pid):
            owner = f"pid {pid}"
        else:
            owner = "另一个进程（不是本脚本启动的）"
        print(f"运行中：http://127.0.0.1:{port}（{owner}）")
        extra = len(twin_pids(port))
        if extra > 1:
            print(f"注意：端口上有 {extra} 个 Twin 进程，旧的没退干净；跑 python -m twin.service restart 收掉")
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
    parser.add_argument("--port", type=int, default=None,
                        help="默认沿用这个 checkout 上次启动的端口")
    args = parser.parse_args(argv)
    port = args.port or read_port()
    if args.command == "start":
        return start(port)
    if args.command == "stop":
        return stop(port)
    if args.command == "restart":
        return restart(port)
    if args.command == "status":
        return status(port)
    if args.command == "install":
        return install_launchd(port)
    return uninstall_launchd()


if __name__ == "__main__":
    raise SystemExit(main())
