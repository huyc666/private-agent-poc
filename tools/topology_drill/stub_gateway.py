import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

class H(BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(n)
        if self.path.endswith("/chat/completions"):
            try:
                req = json.loads(raw.decode("utf-8") or "{}")
            except Exception:
                req = {}
            if req.get("stream"):
                body = b'data: {"id":"c1","object":"chat.completion.chunk","created":1,"model":"local-default","choices":[{"index":0,"delta":{"role":"assistant","content":"pong-local"},"finish_reason":null}]}\n\ndata: {"id":"c1","object":"chat.completion.chunk","created":1,"model":"local-default","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
            else:
                body = json.dumps({"id":"c1","object":"chat.completion","created":1,"model":"local-default","choices":[{"index":0,"message":{"role":"assistant","content":"pong-local"},"finish_reason":"stop"}],"usage":{"prompt_tokens":2,"completion_tokens":1,"total_tokens":3}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()
    def do_GET(self):
        body = b'{"data":[{"id":"local-default"}]}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a):
        pass

ThreadingHTTPServer(("0.0.0.0", 4000), H).serve_forever()
