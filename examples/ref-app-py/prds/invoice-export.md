# Invoice export

R1. Only users with the billing admin role may export invoices. Other roles must receive 403.
R2. An export must only contain invoices belonging to the requesting user's tenant; invoices of other tenants must never appear.
R3. The existing CSV export format must remain backward compatible: existing columns keep their names and order.
