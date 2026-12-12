"""Seed data for tests and demos."""
from __future__ import annotations

from .auth import hash_password
from .db import Database


def seed(db: Database) -> None:
    db.execute("INSERT INTO tenants (id, name, plan, region) VALUES ('t-acme', 'Acme', 'enterprise', 'us')")
    db.execute("INSERT INTO tenants (id, name, plan, region) VALUES ('t-beta', 'Beta Corp', 'standard', 'eu')")
    db.execute("INSERT INTO users (id, tenant_id, email, password_hash, role) VALUES ('u-1', 't-acme', 'admin@acme.test', ?, 'admin')",
               (hash_password("pw-admin"),))
    db.execute("INSERT INTO users (id, tenant_id, email, password_hash, role) VALUES ('u-2', 't-acme', 'member@acme.test', ?, 'member')",
               (hash_password("pw-member"),))
    db.execute("INSERT INTO users (id, tenant_id, email, password_hash, role) VALUES ('u-3', 't-beta', 'admin@beta.test', ?, 'admin')",
               (hash_password("pw-beta"),))
