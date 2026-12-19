"""The SMTP simulator: captures what the product sends, and injects the failures real mail servers return."""
from __future__ import annotations

import json
import smtplib
import socket
import subprocess
import sys
import time
import urllib.request
from email.message import EmailMessage

import pytest

from plugins._sdk.smtp_sim import SERVER
from plugins._sdk.stubs import dependency_env, dependency_services


def _free() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def sim():
    smtp, http = _free(), _free()
    p = subprocess.Popen([sys.executable, "-c", SERVER], env={"SMTP_PORT": str(smtp), "HTTP_PORT": str(http), "PATH": "/usr/bin:/bin"})
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", smtp), timeout=0.2).close()
            urllib.request.urlopen(f"http://127.0.0.1:{http}/", timeout=1)
            break
        except OSError:
            time.sleep(0.1)
    yield smtp, f"http://127.0.0.1:{http}"
    p.terminate()
    p.wait(timeout=5)


def _send(port: int, to: str, subject: str = "Hello") -> None:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = "news@example.com", to, subject
    m["List-Unsubscribe"] = "<https://example.com/u/1>"
    m.set_content("Hi there")
    with smtplib.SMTP("127.0.0.1", port, timeout=5) as s:
        s.send_message(m)


def _api(url: str, method: str = "GET", body=None):
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=5))


def test_captures_messages_with_headers(sim):
    port, url = sim
    _send(port, "Ann@Example.com", "Welcome")
    msgs = _api(f"{url}/api/messages?to=ann@example.com")
    assert len(msgs) == 1 and msgs[0]["subject"] == "Welcome" and "Hi there" in msgs[0]["body"]
    assert msgs[0]["headers"]["List-Unsubscribe"] == "<https://example.com/u/1>"
    assert _api(f"{url}/api/messages", "DELETE")["cleared"] and _api(f"{url}/api/messages") == []


def test_injects_hard_bounces_deferrals_throttling_and_silent_drops(sim):
    port, url = sim
    _api(f"{url}/api/faults", "POST", {"reject": {"gone@example.com": "550 5.1.1 User unknown"},
                                         "defer": {"busy@example.com": "421 4.7.0 Try again later"}, "drop": ["lost@example.com"]})
    with pytest.raises(smtplib.SMTPRecipientsRefused) as e:
        _send(port, "gone@example.com")
    assert e.value.recipients["gone@example.com"][0] == 550
    with pytest.raises(smtplib.SMTPRecipientsRefused) as e:
        _send(port, "busy@example.com")
    assert e.value.recipients["busy@example.com"][0] == 421
    _send(port, "lost@example.com")                      # accepted (250) ...
    assert _api(f"{url}/api/messages?to=lost@example.com") == []   # ... but never delivered
    _api(f"{url}/api/faults", "POST", {"throttle_after": 1})
    _send(port, "a@example.com")
    with pytest.raises(smtplib.SMTPRecipientsRefused):
        _send(port, "b@example.com")                     # provider rate limit after the first message


def test_dependency_config_gives_the_product_smtp_and_the_tests_the_mailbox():
    deps = [{"name": "mail", "kind": "smtp", "env": "SMTP_URL", "url": "smtp://{host}:{port}", "env_host": "SMTP_HOST", "env_port": "SMTP_PORT", "port": 8025}]
    env = dependency_env(deps)
    assert env == {"SMTP_URL": "smtp://mail:2525", "SMTP_HOST": "mail", "SMTP_PORT": "2525", "QA_MAILBOX_URL": "http://mail:8025"}
    spec = dependency_services(deps)[0]
    assert spec.name == "mail" and spec.port == 8025 and spec.health_path == "/"
