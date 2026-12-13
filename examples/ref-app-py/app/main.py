"""Application entry point."""
from __future__ import annotations

import os

from fastapi import FastAPI

from . import assist, auth, checkout, export, invoices, orders
from .db import get_db
from .observability import request_context
from .seed import seed

app = FastAPI(title="ref-app-py", version="1.2.0")
if os.environ.get("REF_APP_SEED"):
    seed(get_db())  # demo data for non-production environments (never set in production deployments)
app.middleware("http")(request_context)
for r in (auth.router, orders.router, invoices.router, checkout.router, export.router, assist.router):
    app.include_router(r)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
