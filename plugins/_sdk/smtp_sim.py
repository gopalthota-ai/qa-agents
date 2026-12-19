"""SMTP simulator for the sandbox: a test mail server the product sends to, with an HTTP API for tests and fault injection.

SMTP (default port 2525): EHLO/HELO, MAIL FROM, RCPT TO, DATA, RSET, NOOP, QUIT. Each accepted message is kept in memory with its
envelope, headers and body. HTTP (the service port, default 8025):
  GET    /api/messages               captured messages (newest last); ?to=addr filters by recipient
  DELETE /api/messages               forget captured messages
  GET    /api/faults | POST /api/faults   read or replace the fault rules
  GET    /                           health
Fault rules (JSON, from SMTP_FAULTS or POST /api/faults):
  {"reject": {"user@x": "550 5.1.1 User unknown"},   per-recipient permanent failure (hard bounce)
   "defer":  {"user@x": "421 4.7.0 Try again later"}, per-recipient temporary failure (soft bounce)
   "throttle_after": 100,                             421 for every message after the first N (provider rate limit)
   "drop":   ["user@x"]}                              accepted with 250 but not delivered (lost after acceptance)
Standard library only, so it runs in a plain python image with no installation.
"""

SERVER = r'''
import asyncio, json, os, threading, time
from email import message_from_bytes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

MESSAGES, LOCK = [], threading.Lock()
FAULTS = json.loads(os.environ.get("SMTP_FAULTS", "{}") or "{}")
COUNT = {"accepted": 0}

def addr(arg):
    a = arg.split(":", 1)[-1].strip()
    return a.strip("<>").split(" ")[0].strip("<>").lower()

async def session(reader, writer):
    def send(line):
        writer.write((line + "\r\n").encode())
    send("220 qa-smtp-simulator ready")
    mail_from, rcpts = None, []
    while True:
        line = await reader.readline()
        if not line:
            break
        cmd = line.decode(errors="replace").rstrip("\r\n")
        verb = cmd[:4].upper()
        if verb in ("EHLO", "HELO"):
            send("250-qa-smtp-simulator" if verb == "EHLO" else "250 qa-smtp-simulator")
            if verb == "EHLO":
                send("250 8BITMIME")
        elif verb == "MAIL":
            mail_from, rcpts = addr(cmd), []
            send("250 2.1.0 OK")
        elif verb == "RCPT":
            to = addr(cmd)
            if to in FAULTS.get("reject", {}):
                send(FAULTS["reject"][to])
            elif to in FAULTS.get("defer", {}):
                send(FAULTS["defer"][to])
            elif FAULTS.get("throttle_after") is not None and COUNT["accepted"] >= int(FAULTS["throttle_after"]):
                send("421 4.7.0 Rate limit exceeded, try again later")
            else:
                rcpts.append(to)
                send("250 2.1.5 OK")
        elif verb == "DATA":
            if not rcpts:
                send("554 5.5.1 No valid recipients")
                continue
            send("354 End data with <CR><LF>.<CR><LF>")
            data = b""
            while True:
                chunk = await reader.readline()
                if chunk in (b".\r\n", b".\n") or not chunk:
                    break
                data += chunk[1:] if chunk.startswith(b"..") else chunk
            msg = message_from_bytes(data)
            body = msg.get_payload(decode=True) if not msg.is_multipart() else b"\n".join(
                p.get_payload(decode=True) or b"" for p in msg.walk() if not p.is_multipart())
            delivered = [r for r in rcpts if r not in FAULTS.get("drop", [])]
            COUNT["accepted"] += 1
            if delivered:
                with LOCK:
                    MESSAGES.append({"from": mail_from, "to": delivered, "subject": msg.get("Subject", ""), "headers": dict(msg.items()),
                                     "body": (body or b"").decode(errors="replace"), "received_at": time.time()})
            send("250 2.0.0 Message accepted")
            mail_from, rcpts = None, []
        elif verb == "RSET":
            mail_from, rcpts = None, []
            send("250 OK")
        elif verb == "NOOP":
            send("250 OK")
        elif verb == "QUIT":
            send("221 Bye")
            await writer.drain()
            break
        else:
            send("502 5.5.2 Command not recognised")
        await writer.drain()
    writer.close()

class Http(BaseHTTPRequestHandler):
    def _json(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data))); self.end_headers()
        self.wfile.write(data)
    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/api/messages":
            to = (parse_qs(u.query).get("to") or [None])[0]
            with LOCK:
                out = [m for m in MESSAGES if not to or to.lower() in m["to"]]
            return self._json(200, out)
        if u.path == "/api/faults":
            return self._json(200, FAULTS)
        return self._json(200, {"status": "ok", "messages": len(MESSAGES)})
    def do_DELETE(self):
        with LOCK:
            MESSAGES.clear()
        COUNT["accepted"] = 0
        self._json(200, {"cleared": True})
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        FAULTS.clear(); FAULTS.update(json.loads(self.rfile.read(n) or b"{}"))
        COUNT["accepted"] = 0
        self._json(200, FAULTS)
    def log_message(self, *a):
        pass

threading.Thread(target=ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("HTTP_PORT", "8025"))), Http).serve_forever, daemon=True).start()
async def main():
    server = await asyncio.start_server(session, "0.0.0.0", int(os.environ.get("SMTP_PORT", "2525")))
    async with server:
        await server.serve_forever()
asyncio.run(main())
'''

SMTP_PORT = 2525
