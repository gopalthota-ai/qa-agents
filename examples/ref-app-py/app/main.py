"""Application entry point."""
from __future__ import annotations

from fastapi import FastAPI

from . import auth, checkout, export, invoices, orders
from .observability import request_context

app = FastAPI(title="ref-app-py", version="1.2.0")
app.middleware("http")(request_context)
for r in (auth.router, orders.router, invoices.router, checkout.router, export.router):
    app.include_router(r)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
