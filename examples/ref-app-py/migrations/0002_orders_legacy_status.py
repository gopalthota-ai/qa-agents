"""Migration 0002: keep orders.legacy_status for one release, then drop (scenario s002 drops it early)."""
from __future__ import annotations

revision = "0002"
down_revision = "0001"


def upgrade(conn) -> None:
    conn.execute("UPDATE orders SET status = COALESCE(status, legacy_status)")


def downgrade(conn) -> None:
    conn.execute("UPDATE orders SET legacy_status = status")
