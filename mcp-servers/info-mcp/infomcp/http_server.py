"""极简 HTTP 服务（标准库，无额外依赖），供你自己写的数字分身 agent 调用。

接口：
  GET  /health
  POST /submit   {input, kind, language, cookies}      -> {task_id}
  POST /process  {input, ..., max_wait}                 -> 结果 或 进行中
  GET  /tasks               列出任务
  GET  /tasks/<id>?timeout=120   等待/查询
  GET  /result/<id>         完整结果
  POST /cancel/<id>         取消
"""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .service import get_service


def run_http(host="127.0.0.1", port=8765):
    svc = get_service()
    svc.pool.start()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlparse(self.path)
            parts = u.path.strip("/").split("/")
            q = parse_qs(u.query)
            if u.path == "/health":
                return self._send(200, {"ok": True})
            if parts[0] == "tasks" and len(parts) >= 2:
                return self._send(200, svc.wait(parts[1], int(q.get("timeout", ["0"])[0])))
            if u.path == "/tasks":
                return self._send(200, svc.list(limit=int(q.get("limit", ["20"])[0])))
            if parts[0] == "result" and len(parts) >= 2:
                return self._send(200, svc.result(parts[1]))
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            u = urlparse(self.path)
            length = int(self.headers.get("Content-Length", 0) or 0)
            raw = self.rfile.read(length) if length else b"{}"
            try:
                data = json.loads(raw or b"{}")
            except Exception:
                data = {}
            parts = u.path.strip("/").split("/")
            inp = data.get("input", "")
            kind = data.get("kind", "auto")
            language = data.get("language", "auto")
            cookies = data.get("cookies")
            translate = bool(data.get("translate", False))
            if u.path == "/submit":
                return self._send(200, {"task_id": svc.submit(inp, kind, language, cookies, translate)})
            if u.path == "/process":
                return self._send(200, svc.process(inp, kind, language, cookies, translate,
                                                   max_wait=int(data.get("max_wait", 55))))
            if parts[0] == "cancel" and len(parts) >= 2:
                return self._send(200, svc.cancel(parts[1]))
            return self._send(404, {"error": "not found"})

    srv = ThreadingHTTPServer((host, port), Handler)
    print(f"infomcp HTTP: http://{host}:{port}", flush=True)
    srv.serve_forever()
