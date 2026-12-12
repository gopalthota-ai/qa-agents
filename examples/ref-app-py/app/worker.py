"""Webhook delivery worker. Scenario s008 adds an unbounded retry loop here."""
from __future__ import annotations

import json
import uuid
from collections.abc import Callable

from .db import get_db
from .observability import incr

MAX_ATTEMPTS = 3


def enqueue_webhook(tenant_id: str, url: str, payload: dict) -> str:
    wid = f"wh-{uuid.uuid4().hex[:8]}"
    get_db().execute("INSERT INTO webhooks (id, tenant_id, url, payload) VALUES (?, ?, ?, ?)",
                     (wid, tenant_id, url, json.dumps(payload)))
    return wid


def deliver_pending(send: Callable[[str, dict], bool]) -> int:
    delivered = 0
    for row in get_db().query("SELECT * FROM webhooks WHERE delivered = 0 AND attempts < ?", (MAX_ATTEMPTS,)):
        ok = send(row["url"], json.loads(row["payload"]))
        get_db().execute("UPDATE webhooks SET attempts = attempts + 1, delivered = ? WHERE id = ?", (int(ok), row["id"]))
        incr("webhooks.delivered" if ok else "webhooks.failed")
        delivered += int(ok)
    return delivered
