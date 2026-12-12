import type { Invoice, Page } from "./api";

export function pageCount(page: Page<Invoice>): number {
  return Math.max(1, Math.ceil(page.total / page.size));
}

export function formatTotal(inv: Invoice): string {
  return `${inv.customerId}: $${(inv.totalCents / 100).toFixed(2)}`;
}

export function renderRows(page: Page<Invoice>): string[] {
  return page.items.map(formatTotal);
}
