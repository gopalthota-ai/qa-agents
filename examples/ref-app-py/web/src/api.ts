// Thin client over the ref-app API. Field names mirror app/models.py.
export interface Invoice { id: string; orderId: string; customerId: string; totalCents: number }
export interface Page<T> { items: T[]; page: number; size: number; total: number }
export interface Order { id: string; customer_id: string; amount_cents: number; status: string }

export class ApiClient {
  constructor(private baseUrl: string, private token: string) {}

  private headers(): Record<string, string> {
    return { Authorization: `Bearer ${this.token}`, "Content-Type": "application/json" };
  }

  async listInvoices(page = 1, size = 20): Promise<Page<Invoice>> {
    const r = await fetch(`${this.baseUrl}/invoices?page=${page}&size=${size}`, { headers: this.headers() });
    return r.json();
  }

  async createOrder(customerId: string, amountCents: number): Promise<Order> {
    const r = await fetch(`${this.baseUrl}/orders`, {
      method: "POST", headers: this.headers(),
      body: JSON.stringify({ customer_id: customerId, amount_cents: amountCents }),
    });
    return r.json();
  }

  async refresh(): Promise<string> {
    const r = await fetch(`${this.baseUrl}/auth/refresh`, { method: "POST", headers: this.headers() });
    const body = await r.json();
    this.token = body.token;
    return this.token;
  }
}
