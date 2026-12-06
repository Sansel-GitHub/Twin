import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "examples" / "tools" / "content-analyze" / "run.py"


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("content-length", "0"))
        body = json.loads(self.rfile.read(length))
        assert body["model"] == "qwen-test"
        assert body["messages"][1]["content"].find("广告") >= 0
        analysis = {
            "score": "88分",
            "verdict": "真实经历带来信任",
            "summary": "强在具体数字，弱在结尾没有行动建议。",
            "hook": "我投一万广告只卖一万",
            "strengths": [{"point": "真实经历", "evidence": "投一万广告只卖一万", "traffic": "容易共鸣"}],
            "audience": "中小企业老板",
            "angles": "广告预算怎么花才不冤",
            "risks": "缺少具体数据",
        }
        payload = {"choices": [{"message": {"content": json.dumps(analysis, ensure_ascii=False)}}]}
        data = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def test_analysis_tool_normalizes_model_output(tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        source = tmp_path / "transcript.txt"
        source.write_text("[0.1 - 1.0] 我投一万广告只卖一万。\n[1.0 - 2.0] 广告复制不了信任。\n", encoding="utf-8")
        output = tmp_path / "output"
        output.mkdir()
        request = {"input": {"max_chars": 4000}, "files": {"text": str(source)},
                   "output_dir": str(output)}
        env = {
            "PATH": os.environ.get("PATH", ""),
            "PYTHONIOENCODING": "utf-8",
            "TWIN_LOCAL_MODEL_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
            "TWIN_LOCAL_CHAT_MODEL": "qwen-test",
            "TWIN_MODEL_TTL": "0",
        }
        completed = subprocess.run(
            [sys.executable, str(TOOL)], input=json.dumps(request, ensure_ascii=False),
            text=True, capture_output=True, env=env, timeout=30,
        )
        assert completed.returncode == 0, completed.stdout + completed.stderr
        result = json.loads(completed.stdout)
        analysis = result["output"]
        assert analysis["score"] == 88
        assert analysis["hook"] == {"text": "我投一万广告只卖一万", "type": "", "why": ""}
        assert analysis["angles"] == ["广告预算怎么花才不冤"]
        assert analysis["risks"] == ["缺少具体数据"]
        assert analysis["model"] == "qwen-test"
        assert (output / "analysis.json").is_file()
        assert (output / "analysis.md").is_file()
    finally:
        server.shutdown()
        server.server_close()


class OverflowHandler(BaseHTTPRequestHandler):
    calls = []

    def do_POST(self):
        length = int(self.headers.get("content-length", "0"))
        body = json.loads(self.rfile.read(length))
        prompt = body["messages"][1]["content"]
        self.calls.append(len(prompt))
        if len(self.calls) == 1:
            data = json.dumps({"error": "request (9000 tokens) exceeds the available context size (8192 tokens)"},
                              ensure_ascii=False).encode()
            self.send_response(400)
        else:
            analysis = {
                "score": 70, "verdict": "缩窗后成功", "summary": "测试",
                "hook": {"text": "", "type": "", "why": ""},
                "strengths": [{"point": "重试", "evidence": "上下文超限后缩小", "traffic": "保持可用"}],
                "audience": "测试", "angles": ["测试"], "risks": ["测试"],
            }
            data = json.dumps({"choices": [{"message": {"content": json.dumps(analysis, ensure_ascii=False)}}]},
                              ensure_ascii=False).encode()
            self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def test_analysis_tool_retries_with_smaller_context(tmp_path):
    OverflowHandler.calls = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), OverflowHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        source = tmp_path / "long.txt"
        source.write_text("这是一段很长的测试内容。" * 1200, encoding="utf-8")
        output = tmp_path / "output"
        output.mkdir()
        request = {"input": {"max_chars": 6000}, "files": {"text": str(source)},
                   "output_dir": str(output)}
        env = {
            "PATH": os.environ.get("PATH", ""),
            "PYTHONIOENCODING": "utf-8",
            "TWIN_LOCAL_MODEL_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
            "TWIN_LOCAL_CHAT_MODEL": "qwen-test",
            "TWIN_MODEL_TTL": "0",
        }
        completed = subprocess.run(
            [sys.executable, str(TOOL)], input=json.dumps(request, ensure_ascii=False),
            text=True, capture_output=True, env=env, timeout=30,
        )
        assert completed.returncode == 0, completed.stdout + completed.stderr
        assert json.loads(completed.stdout)["output"]["score"] == 70
        assert len(OverflowHandler.calls) == 2
        assert OverflowHandler.calls[1] < OverflowHandler.calls[0]
    finally:
        server.shutdown()
        server.server_close()
