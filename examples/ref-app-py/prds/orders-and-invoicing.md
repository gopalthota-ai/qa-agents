# Orders and invoicing

OR-1. A signed-in user can create an order for their own tenant and list only their tenant's orders.
OR-2. A user can view an order by id; orders of another tenant are never returned.
OR-3. An order moves from pending to paid, and from paid to shipped; other status changes are refused.
OR-4. An invoice can be issued from an existing order; issuing from an unknown order is refused.
OR-5. The invoice total is the order amount plus a plan fee (2.5% on the standard plan, 1% on the enterprise plan) plus regional tax.
OR-6. The invoice list is paged: at most 50 invoices per page.
