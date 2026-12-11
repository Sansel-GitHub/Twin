import os
import subprocess

from twin import service


def test_render_launchd_points_at_this_checkout(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "ROOT", tmp_path)
    monkeypatch.setattr(service, "LOG_FILE", tmp_path / "logs" / "twin.log")
    xml = service.render_launchd(2400)
    assert "<string>ai.twin.server</string>" in xml
    assert f"<string>{tmp_path}</string>" in xml
    assert "<string>2400</string>" in xml
    assert "twin.main:app" in xml
    assert "<key>RunAtLoad</key><true/>" in xml


def test_read_pid_handles_missing_and_garbage(tmp_path):
    path = tmp_path / "twin.pid"
    assert service.read_pid(path) is None
    path.write_text("not-a-pid", encoding="utf-8")
    assert service.read_pid(path) is None
    path.write_text("12345\n", encoding="utf-8")
    assert service.read_pid(path) == 12345


def test_alive_distinguishes_running_and_finished_processes():
    assert service.alive(os.getpid()) is True
    finished = subprocess.Popen(["true"])
    finished.wait(timeout=10)
    assert service.alive(finished.pid) is False


def test_health_ok_is_false_for_a_closed_port():
    assert service.health_ok(9, timeout=0.3) is False


def test_twin_pids_only_counts_twin_listeners(monkeypatch):
    monkeypatch.setattr(service, "port_pids", lambda port: [11, 22])
    monkeypatch.setattr(service, "_cmdline", lambda pid: "uvicorn twin.main:app" if pid == 11 else "Google Chrome")
    assert service.twin_pids(2345) == [11]


def test_stop_boots_out_launchd_and_reaps_leftovers(tmp_path, monkeypatch):
    """launchd 还托管着的时候只杀进程会被立刻拉回来，所以先摘 launchd。"""
    calls = []
    monkeypatch.setattr(service, "PID_FILE", tmp_path / "twin.pid")
    monkeypatch.setattr(service, "launchd_loaded", lambda: True)
    monkeypatch.setattr(service, "read_pid", lambda path=None: None)
    monkeypatch.setattr(service, "twin_pids", lambda port: [4242])
    monkeypatch.setattr(service, "feishu_pids", lambda root=None: [])
    monkeypatch.setattr(service, "terminate", lambda pid: calls.append(("kill", pid)))
    monkeypatch.setattr(service.subprocess, "run",
                        lambda cmd, **kwargs: calls.append(("run", cmd)) or subprocess.CompletedProcess(cmd, 0))
    assert service.stop(2345) == 0
    assert ("run", ["launchctl", "bootout", f"gui/{os.getuid()}/ai.twin.server"]) in calls
    assert ("kill", 4242) in calls


def test_start_refuses_when_port_is_taken_by_something_else(monkeypatch):
    monkeypatch.setattr(service, "launchd_loaded", lambda: False)
    monkeypatch.setattr(service, "health_ok", lambda port, timeout=1.0: False)
    monkeypatch.setattr(service, "port_pids", lambda port: [999])
    assert service.start(2345) == 1


def test_port_is_remembered_per_checkout(tmp_path, monkeypatch):
    """一台机器上装了几个 checkout 时，restart 不能一律回落到 2345 去踩别人。"""
    monkeypatch.setattr(service, "PORT_FILE", tmp_path / "twin.port")
    assert service.read_port() == 2345
    (tmp_path / "twin.port").write_text("2350\n", encoding="utf-8")
    assert service.read_port() == 2350
    (tmp_path / "twin.port").write_text("garbage", encoding="utf-8")
    assert service.read_port() == 2345


def test_start_records_the_port_even_when_it_is_already_running(tmp_path, monkeypatch):
    """否则 restart 会回到默认 2345，把同一台机器上的另一个实例顶掉。"""
    monkeypatch.setattr(service, "PORT_FILE", tmp_path / "twin.port")
    monkeypatch.setattr(service, "launchd_loaded", lambda: False)
    monkeypatch.setattr(service, "health_ok", lambda port, timeout=1.0: True)
    assert service.start(2350) == 0
    assert (tmp_path / "twin.port").read_text(encoding="utf-8") == "2350"


def test_feishu_processes_of_other_checkouts_are_left_alone(monkeypatch, tmp_path):
    """只收属于本仓库的飞书进程；同一台机器上另一个 checkout 的实例不动。"""
    here, other = tmp_path / "here", tmp_path / "other"
    here.mkdir()
    other.mkdir()
    listing = """101 /usr/bin/python -m twin.feishu
202 /usr/bin/python -m uvicorn twin.main:app
303 /usr/bin/python -m twin.feishu --serve"""
    monkeypatch.setattr(service.subprocess, "run",
                        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 0, stdout=listing))
    monkeypatch.setattr(service, "_cwd", lambda pid: {101: here, 303: other}.get(pid))
    assert service.feishu_pids(here) == [101]
