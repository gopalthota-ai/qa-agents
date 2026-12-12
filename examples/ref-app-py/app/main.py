"""Skeleton. Phase 1 expands this into the first reference application."""
from fastapi import FastAPI

app = FastAPI(title="ref-app-py")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
