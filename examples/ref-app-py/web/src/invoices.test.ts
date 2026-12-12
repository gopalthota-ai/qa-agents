import { describe, expect, it } from "vitest";
import { formatTotal, pageCount } from "./invoices";

describe("invoices view", () => {
  it("computes page count", () => {
    expect(pageCount({ items: [], page: 1, size: 20, total: 41 })).toBe(3);
  });
  it("formats totals", () => {
    expect(formatTotal({ id: "i", orderId: "o", customerId: "c1", totalCents: 10100 })).toBe("c1: $101.00");
  });
});
