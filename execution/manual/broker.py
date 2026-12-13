"""Action broker for browser agents (plan §15): the agent only proposes; the broker decides, outside the agent and without an LLM.

- only allowlisted action kinds;
- navigation only to the environment's own hosts (base_url + allowed_hosts), http(s) only;
- credentials are never typed as literals: a field that looks like a credential accepts only `{{secret:NAME}}`, the secret must be
  configured for the job, and production gets no credentials at all;
- in production, clicks that commit money or destroy data are refused (production is benign-only);
- an action budget per case; every decision goes to the audit log.

The sandbox repeats the host check, and the egress proxy enforces it at the network, so a broker bug alone cannot reach another host."""
from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass

from qa_core.schemas import EnvClass, Environment

from .cases import BrowserAction

ALLOWED_KINDS = {"goto", "click", "fill", "select", "expect_text", "screenshot", "wait"}
CREDENTIAL_FIELD = re.compile(r"(pass(word|wd)?|secret|token|api[_-]?key|card|cvv|cvc|ssn|iban|otp|pin\b)", re.IGNORECASE)
CREDENTIAL_VALUE = re.compile(r"(sk-[A-Za-z0-9]{8,}|AKIA[0-9A-Z]{12,}|eyJ[A-Za-z0-9_-]{10,}\.|\b\d{13,19}\b)")
SECRET_REF = re.compile(r"^\{\{secret:([A-Z][A-Z0-9_]{1,40})\}\}$")
PROD_COMMIT = re.compile(r"(delete|remove|destroy|purge|pay|purchase|checkout|transfer|place order|confirm order|submit payment|refund)", re.IGNORECASE)


@dataclass
class BrokerDecision:
    allowed: bool
    reason: str


class ActionBroker:
    def __init__(self, env: Environment, *, secrets: set[str] | None = None, audit=None, actor: str = "browser-agent", max_actions: int = 200):
        self.env, self.secrets, self.audit, self.actor, self.max_actions = env, set(secrets or ()), audit, actor, max_actions
        hosts = set(env.allowed_hosts)
        if env.base_url:
            hosts.add(urllib.parse.urlsplit(env.base_url).hostname or "")
        self.hosts = {h for h in hosts if h}
        self.count = 0

    def _resolve_url(self, target: str) -> str:
        if target.startswith("/") and self.env.base_url:
            return self.env.base_url.rstrip("/") + target
        return target

    def check(self, a: BrowserAction) -> BrokerDecision:
        d = self._check(a)
        if self.audit:
            self.audit.record(self.actor, "broker.allow" if d.allowed else "broker.deny", self.env.id, kind=a.kind, target=a.target[:200],
                              reason=d.reason, value=("<secret ref>" if SECRET_REF.match(a.value or "") else ("<redacted>" if a.value else "")))
        return d

    def _check(self, a: BrowserAction) -> BrokerDecision:
        self.count += 1
        if self.count > self.max_actions:
            return BrokerDecision(False, f"action budget of {self.max_actions} exceeded")
        if a.kind not in ALLOWED_KINDS:
            return BrokerDecision(False, f"action kind {a.kind!r} is not allowed")
        if a.kind == "goto":
            u = urllib.parse.urlsplit(self._resolve_url(a.target))
            if u.scheme not in ("http", "https"):
                return BrokerDecision(False, f"scheme {u.scheme or '?'!r} is not allowed")
            if (u.hostname or "") not in self.hosts:
                return BrokerDecision(False, f"host {u.hostname!r} is outside environment {self.env.id} ({sorted(self.hosts)})")
            if u.username or u.password:
                return BrokerDecision(False, "credentials in URLs are not allowed")
        if a.kind in ("fill", "select"):
            ref = SECRET_REF.match(a.value or "")
            if CREDENTIAL_FIELD.search(a.target) or ref:
                if self.env.env_class == EnvClass.PROD:
                    return BrokerDecision(False, "no credentials are entered in production")
                if not ref:
                    return BrokerDecision(False, "a credential field accepts only a {{secret:NAME}} reference, never a literal")
                if ref.group(1) not in self.secrets:
                    return BrokerDecision(False, f"secret {ref.group(1)} is not provided for this job")
            elif CREDENTIAL_VALUE.search(a.value or ""):
                return BrokerDecision(False, "the value looks like a credential or card number")
        if a.kind == "click" and self.env.env_class == EnvClass.PROD and PROD_COMMIT.search(a.target):
            return BrokerDecision(False, "production is read-only for agents: committing or destructive clicks are refused")
        return BrokerDecision(True, "allowed")
