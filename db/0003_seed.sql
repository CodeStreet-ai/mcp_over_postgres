-- Demo data + control-plane rows. API keys are generated at migrate time with
-- their SHA-256 hashes inserted; see migrate.py. Here we seed the tenant row
-- data (distinct per tenant so isolation is observable) and the two demo API
-- keys. Re-running is idempotent (guarded by existence checks).

-- ---- tenant registry rows --------------------------------------------------
INSERT INTO mcp.mcp_tenants (tenant_id, name, role_name, schema_name, status, default_scope)
VALUES
 ('11111111-1111-1111-1111-111111111111', 'Acme (demo A)', 'tenant_a_reader', 'tenant_a', 'active', '{query,sql,export}'),
 ('22222222-2222-2222-2222-222222222222', 'Globex (demo B)', 'tenant_b_reader', 'tenant_b', 'active', '{query,sql,export}')
ON CONFLICT (tenant_id) DO NOTHING;

-- ---- tenant A data --------------------------------------------------------
INSERT INTO tenant_a.customers (name, industry, country, mrr, plan, active)
SELECT * FROM (VALUES
   ('Northwind Traders',    'retail',    'US', 4200.00, 'enterprise', true),
   ('Contoso Ltd',          'finance',   'UK', 1800.00, 'growth',     true),
   ('Acme Corp (A side)',   'manufact',  'US', 750.00,   'starter',    false)
) AS v(name, industry, country, mrr, plan, active)
WHERE NOT EXISTS (SELECT 1 FROM tenant_a.customers);

INSERT INTO tenant_a.orders (customer_id, order_no, amount, currency, status)
SELECT c.id,
       'A-' || rn,
       round(rn * 25.50, 2),
       'USD',
       CASE WHEN rn % 3 = 0 THEN 'paid' ELSE 'open' END
FROM (SELECT id, row_number() OVER (ORDER BY id) AS rn FROM tenant_a.customers) c
WHERE NOT EXISTS (SELECT 1 FROM tenant_a.orders);

-- ---- tenant B data (distinct) --------------------------------------------
INSERT INTO tenant_b.customers (name, industry, country, mrr, plan, active)
SELECT * FROM (VALUES
   ('Initech',        'software',     'US', 1200.00, 'growth',     true),
   ('Umbrella Co',    'pharma',       'JP', 9800.00, 'enterprise', true),
   ('Wayne Ent',      'conglomerate', 'US', 560.00,   'starter',   false)
) AS v(name, industry, country, mrr, plan, active)
WHERE NOT EXISTS (SELECT 1 FROM tenant_b.customers);

INSERT INTO tenant_b.orders (customer_id, order_no, amount, currency, status)
SELECT c.id,
       'B-' || rn,
       round(rn * 13.25, 2),
       'USD',
       CASE WHEN rn % 2 = 0 THEN 'paid' ELSE 'open' END
FROM (SELECT id, row_number() OVER (ORDER BY id) AS rn FROM tenant_b.customers) c
WHERE NOT EXISTS (SELECT 1 FROM tenant_b.orders);
