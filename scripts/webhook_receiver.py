"""Local webhook receiver: logs each request to $OF_STATE_DIR/received.jsonl and
verifies the Standard Webhooks signature with the secret in $OF_STATE_DIR/secret
(if present). OF_BIND (default 127.0.0.1) and port 9911."""
import base64, hashlib, hmac, json, os, sys, time

STATE = os.environ.get("OF_STATE_DIR", "/tmp/smoke")
from http.server import BaseHTTPRequestHandler, HTTPServer

class H(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("content-length", 0)))
        ok = None
        try:
            secret = open(f"{STATE}/secret").read().strip()
            key = base64.b64decode(secret.removeprefix("whsec_"))
            content = f"{self.headers['webhook-id']}.{self.headers['webhook-timestamp']}.".encode() + body
            exp = base64.b64encode(hmac.new(key, content, hashlib.sha256).digest()).decode()
            ok = any(s.split(",", 1)[1] == exp for s in self.headers["webhook-signature"].split())
        except FileNotFoundError:
            pass
        rec = {"t": time.time(), "type": json.loads(body)["type"], "id": self.headers["webhook-id"],
               "sig_ok": ok, "data": json.loads(body)["data"]}
        with open(f"{STATE}/received.jsonl", "a") as f:
            f.write(json.dumps(rec) + "\n")
        self.send_response(204); self.end_headers()
    def log_message(self, *a): pass

HTTPServer((os.environ.get("OF_BIND", "127.0.0.1"), 9911), H).serve_forever()
