"""Host-allowlisting egress proxy for sandboxed jobs (plan §7, §15). A job that may reach the outside runs on a job-private *internal*
network whose only route out is this proxy, which is also attached to the upstream network. The proxy forwards plain HTTP (absolute-form
requests) and tunnels HTTPS (CONNECT) only to hosts in the job's effective allowlist (job request ∩ environment allowed_hosts), refuses
everything else with 403, and logs every decision as JSON lines that become job evidence (`egress.log`). The job never holds a route
to anything but the proxy, so a tool that ignores proxy settings simply has no network."""
from __future__ import annotations

PROXY_IMAGE = "python:3.12-slim"
PROXY_ALIAS = "egress-proxy"
PROXY_PORT = 3128

PROXY_SCRIPT = r'''
import fnmatch, http.client, json, os, select, socket, sys, time, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ALLOW = [h.strip().lower() for h in os.environ.get("EGRESS_ALLOW", "").split(",") if h.strip()]
PORT = int(os.environ.get("EGRESS_PORT", "3128"))

def allowed(host, port):
    host = (host or "").lower().strip("[]")
    for pat in ALLOW:
        p_host, _, p_port = pat.partition(":") if pat.count(":") == 1 else (pat, "", "")
        if fnmatch.fnmatch(host, p_host) and (not p_port or str(port) == p_port):
            return True
    return False

def log(**kw):
    kw["ts"] = round(time.time(), 3)
    sys.stdout.write(json.dumps(kw) + "\n"); sys.stdout.flush()

class Proxy(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60

    def log_message(self, *a):
        pass

    def deny(self, host, port):
        log(decision="deny", method=self.command, host=host, port=port, path=self.path[:200])
        body = json.dumps({"error": "egress denied by qa-agents allowlist", "host": host}).encode()
        self.send_response(403); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close"); self.end_headers(); self.wfile.write(body)

    def do_CONNECT(self):
        host, _, port = self.path.rpartition(":")
        port = int(port or 443)
        if not allowed(host, port):
            return self.deny(host, port)
        try:
            up = socket.create_connection((host, port), timeout=30)
        except OSError as e:
            log(decision="error", method="CONNECT", host=host, port=port, error=str(e)[:200])
            self.send_response(502); self.send_header("Content-Length", "0"); self.end_headers(); return
        log(decision="allow", method="CONNECT", host=host, port=port)
        self.send_response(200, "Connection established"); self.end_headers()
        conns = [self.connection, up]
        try:
            while True:
                r, _, x = select.select(conns, [], conns, 60)
                if x or not r:
                    break
                for s in r:
                    data = s.recv(65536)
                    if not data:
                        return
                    (up if s is self.connection else self.connection).sendall(data)
        finally:
            up.close()

    def forward(self):
        u = urllib.parse.urlsplit(self.path)
        if u.scheme != "http" or not u.hostname:
            return self.deny(u.hostname or "?", u.port or 0)
        port = u.port or 80
        if not allowed(u.hostname, port):
            return self.deny(u.hostname, port)
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else None
        headers = {k: v for k, v in self.headers.items() if k.lower() not in ("proxy-connection", "proxy-authorization", "connection", "keep-alive")}
        try:
            c = http.client.HTTPConnection(u.hostname, port, timeout=30)
            c.request(self.command, (u.path or "/") + (("?" + u.query) if u.query else ""), body=body, headers=headers)
            r = c.getresponse(); data = r.read()
        except OSError as e:
            log(decision="error", method=self.command, host=u.hostname, port=port, error=str(e)[:200])
            self.send_response(502); self.send_header("Content-Length", "0"); self.end_headers(); return
        log(decision="allow", method=self.command, host=u.hostname, port=port, path=(u.path or "/")[:200], status=r.status)
        self.send_response(r.status, r.reason)
        for k, v in r.getheaders():
            if k.lower() not in ("transfer-encoding", "connection", "content-length"):
                self.send_header(k, v)
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = forward

log(decision="start", allow=ALLOW)
ThreadingHTTPServer(("0.0.0.0", PORT), Proxy).serve_forever()
'''
