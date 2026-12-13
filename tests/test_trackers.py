"""Tracker adapters: bodies are redacted; Jira is called with credentials from the environment only (exercised against a local fake)."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from integrations.trackers import FileTracker, JiraTracker, tracker_from_config
from qa_core.schemas import Defect

D = Defect(product_id="p", title="[S1] tenant_isolation: export leaks", severity="S1", test_ids=["test:x"], dedupe_key="k",
           message="Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abcdefghijklmnop leaked")


def test_file_tracker_redacts(tmp_path):
    ref = FileTracker(tmp_path / "defects").file(D)
    text = Path(ref).read_text()
    assert "export leaks" in text and "eyJhbGciOiJIUzI1NiJ9" not in text
    assert isinstance(tracker_from_config(None, tmp_path), FileTracker)


def test_jira_tracker_posts_issue(monkeypatch):
    seen = {}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            seen["path"], seen["auth"] = self.path, self.headers.get("Authorization")
            seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            data = b'{"key": "QA-7"}'
            self.send_response(201); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("JIRA_URL", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.setenv("JIRA_USER", "bot@acme.test")
    monkeypatch.setenv("JIRA_TOKEN", "t0ken")
    try:
        url = JiraTracker("QA").file(D)
    finally:
        srv.shutdown()
    assert url.endswith("/browse/QA-7") and seen["path"] == "/rest/api/2/issue" and seen["auth"].startswith("Basic ")
    fields = seen["body"]["fields"]
    assert fields["project"]["key"] == "QA" and "S1" in fields["labels"] and "eyJhbGciOiJIUzI1NiJ9" not in fields["description"]
