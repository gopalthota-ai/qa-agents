"""API models. Field names are part of the public contract consumed by web/src/api.ts."""
from __future__ import annotations

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    email: str
    password: str


class TokenResponse(BaseModel):
    token: str
    expires_in: int


class OrderCreate(BaseModel):
    customer_id: str
    amount_cents: int = Field(gt=0)


class OrderOut(BaseModel):
    id: str
    customer_id: str
    amount_cents: int
    status: str


class InvoiceOut(BaseModel):
    id: str
    orderId: str
    customerId: str
    totalCents: int


class Page(BaseModel):
    items: list[InvoiceOut]
    page: int
    size: int
    total: int


class AssistRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class AssistOut(BaseModel):
    summary: str
    model_used: bool
