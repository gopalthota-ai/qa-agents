"""Python SDK for the qa-agents REST API.

    from qa_agents_client import QAClient
    qa = QAClient("https://aiagentgalaxy.ai", token="qa_...")
    qa.onboard("shop", repo_url="https://github.com/acme/shop")
    pkg = qa.analyze_change("shop", base="main", head="feature/x")
    rel = qa.assess_release("shop", candidate="v1.4.0", packs=["release"])
    if rel["decision"] != "RELEASE": ...

Long operations are background jobs; the SDK waits for them unless `wait=False`."""
from __future__ import annotations

import time
from typing import Any

import httpx

__all__ = ["QAClient", "QAError"]


class QAError(RuntimeError):
    def __init__(self, status: int, detail: Any):
        super().__init__(f"{status}: {detail}")
        self.status, self.detail = status, detail


class QAClient:
    def __init__(self, base_url: str, token: str, *, timeout: float = 60.0, client: httpx.Client | None = None):
        self.base = base_url.rstrip("/")
        self.http = client or httpx.Client(base_url=self.base, timeout=timeout)
        self.headers = {"Authorization": f"Bearer {token}"}

    # -- plumbing ------------------------------------------------------------------------------------
    def _req(self, method: str, path: str, **kw) -> Any:
        r = self.http.request(method, f"/api/v1{path}", headers=self.headers, **kw)
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail")
            except ValueError:
                detail = r.text
            raise QAError(r.status_code, detail)
        return r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text

    def wait(self, job: dict, *, poll_s: float = 1.0, timeout_s: float = 3600) -> dict:
        end = time.time() + timeout_s
        while job["status"] in ("queued", "running"):
            if time.time() > end:
                raise TimeoutError(f"job {job['id']} still {job['status']}")
            time.sleep(poll_s)
            job = self._req("GET", f"/jobs/{job['id']}")
        if job["status"] != "succeeded":
            raise QAError(500, job.get("error") or job["status"])
        return job["result"]

    def _job(self, path: str, body: dict, wait: bool) -> dict:
        job = self._req("POST", path, json=body)
        return self.wait(job) if wait else job

    # -- API -------------------------------------------------------------------------------------------
    def whoami(self) -> dict:
        return self._req("GET", "/whoami")

    def products(self) -> list[dict]:
        return self._req("GET", "/products")

    def onboard(self, product_id: str, *, repo_url: str | None = None, path: str | None = None, branch: str | None = None, wait: bool = True) -> dict:
        return self._job("/products", {"product_id": product_id, "repo_url": repo_url, "path": path, "branch": branch}, wait)

    def configure(self, product_id: str, key: str, value: Any) -> dict:
        return self._req("PUT", f"/products/{product_id}/config/{key}", json=value)

    def analyze_change(self, product_id: str, base: str, head: str | None = "HEAD", *, title: str = "", profile: str = "quick", wait: bool = True) -> dict:
        return self._job(f"/products/{product_id}/changes", {"base": base, "head": head, "title": title, "profile": profile}, wait)

    def package(self, product_id: str, run_id: str, markdown: bool = False) -> Any:
        return self._req("GET", f"/products/{product_id}/packages/{run_id}" + ("/markdown" if markdown else ""))

    def automate(self, product_id: str, package: str, *, plugins: list[str] | None = None, enable: list[str] | None = None, environment: str = "test-01",
                 wait: bool = True) -> dict:
        body = {"package": package, "environment": environment, "enable": enable or []}
        if plugins:
            body["plugins"] = plugins
        return self._job(f"/products/{product_id}/automation", body, wait)

    def assess_release(self, product_id: str, candidate: str = "HEAD", since: str | None = None, packs: list[str] | None = None, wait: bool = True) -> dict:
        res = self._job(f"/products/{product_id}/releases", {"candidate": candidate, "since": since, "packs": packs}, wait)
        return self._req("GET", f"/products/{product_id}/releases/{res['release']}") if wait else res

    def replay_release(self, product_id: str, release_id: str) -> dict:
        return self._req("POST", f"/products/{product_id}/releases/{release_id}/replay")

    def defects(self, product_id: str, status: str | None = None) -> list[dict]:
        return self._req("GET", f"/products/{product_id}/defects", params={"status": status} if status else None)

    def grant_waiver(self, gate_id: str, owner: str, reason: str, approved_by: str, expires_in: str, product_id: str | None = None) -> dict:
        return self._req("POST", "/waivers", json={"gate_id": gate_id, "owner": owner, "reason": reason, "approved_by": approved_by,
                                                    "expires_in": expires_in, "product_id": product_id})
