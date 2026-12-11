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
