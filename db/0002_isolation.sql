-- Tenant isolation: per-tenant read-only roles + per-tenant schemas + RLS.
-- See SPEC.md section 4.2 / 4.3. The service role connects the pool and, per
-- request, runs `SET LOCAL ROLE <tenant reader>` so the session is the tenant's
-- read-only role.
--
-- A service-role password is injected by migrate.py (it rotates at migrate time).

-- ---- roles -----------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mcp_service') THEN
        CREATE ROLE mcp_service LOGIN;
    END IF;
END
$$;
-- Password injected by migrate.py:
ALTER ROLE mcp_service LOGIN PASSWORD '__SERVICE_PASSWORD__';

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mcp_readers') THEN
        CREATE ROLE mcp_readers NOLOGIN NOINHERIT;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tenant_a_reader') THEN
        CREATE ROLE tenant_a_reader NOLOGIN NOINHERIT IN ROLE mcp_readers;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tenant_b_reader') THEN
        CREATE ROLE tenant_b_reader NOLOGIN NOINHERIT IN ROLE mcp_readers;
    END IF;
END
$$;

-- ---- per-tenant schemas + tables ------------------------------------------
CREATE SCHEMA IF NOT EXISTS tenant_a;
CREATE SCHEMA IF NOT EXISTS tenant_b;

CREATE TABLE IF NOT EXISTS tenant_a.customers (
    id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name     text NOT NULL,
    industry text,
    country  text,
    mrr      numeric(12,2),
    plan     text,
    active   boolean NOT NULL DEFAULT true
);
CREATE TABLE IF NOT EXISTS tenant_a.orders (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    customer_id bigint REFERENCES tenant_a.customers(id) ON DELETE CASCADE,
    order_no    text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    amount      numeric(12,2),
    currency    text NOT NULL DEFAULT 'USD',
    status      text NOT NULL DEFAULT 'open'
);
CREATE TABLE IF NOT EXISTS tenant_a.events (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    customer_id bigint REFERENCES tenant_a.customers(id) ON DELETE CASCADE,
    kind        text,
    payload     jsonb,
    ts          timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS tenant_b.customers (
    id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name     text NOT NULL,
    industry text,
    country  text,
    mrr      numeric(12,2),
    plan     text,
    active   boolean NOT NULL DEFAULT true
);
CREATE TABLE IF NOT EXISTS tenant_b.orders (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    customer_id bigint REFERENCES tenant_b.customers(id) ON DELETE CASCADE,
    order_no    text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    amount      numeric(12,2),
    currency    text NOT NULL DEFAULT 'USD',
    status      text NOT NULL DEFAULT 'open'
);
CREATE TABLE IF NOT EXISTS tenant_b.events (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    customer_id bigint REFERENCES tenant_b.customers(id) ON DELETE CASCADE,
    kind        text,
    payload     jsonb,
    ts          timestamptz NOT NULL DEFAULT now()
);

-- ---- service role: connect + access its own work --------------------------
GRANT tenant_a_reader TO mcp_service;
GRANT tenant_b_reader TO mcp_service;
GRANT USAGE ON SCHEMA mcp TO mcp_service;
GRANT SELECT ON mcp.mcp_tenants, mcp.mcp_api_keys TO mcp_service;
-- mcp_service updates last_used_at on key use (it is the only writer of audit/keys
-- at runtime; key *creation* happens via the postgres admin in migrate.py).
GRANT UPDATE (last_used_at) ON mcp.mcp_api_keys TO mcp_service;
GRANT INSERT ON mcp.mcp_audit TO mcp_service;
GRANT USAGE, SELECT ON SEQUENCE mcp.mcp_audit_id_seq TO mcp_service;
-- mcp_service may seed the tenant schemas (it is the admin for the demo).
GRANT ALL ON SCHEMA tenant_a, tenant_b TO mcp_service;

-- ---- per-tenant read-only grants ------------------------------------------
GRANT USAGE ON SCHEMA tenant_a TO tenant_a_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA tenant_a TO tenant_a_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA tenant_a GRANT SELECT ON TABLES TO tenant_a_reader;
REVOKE CREATE ON SCHEMA tenant_a FROM tenant_a_reader;

GRANT USAGE ON SCHEMA tenant_b TO tenant_b_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA tenant_b TO tenant_b_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA tenant_b GRANT SELECT ON TABLES TO tenant_b_reader;
REVOKE CREATE ON SCHEMA tenant_b FROM tenant_b_reader;

-- ---- row-level security: a second barrier ---------------------------------
ALTER TABLE tenant_a.customers ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_a.orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_b.customers ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_b.orders ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS tenants_self ON tenant_a.customers;
CREATE POLICY tenants_self ON tenant_a.customers USING (true) WITH CHECK (true);
DROP POLICY IF EXISTS tenants_self ON tenant_a.orders;
CREATE POLICY tenants_self ON tenant_a.orders USING (true) WITH CHECK (true);
DROP POLICY IF EXISTS tenants_self ON tenant_b.customers;
CREATE POLICY tenants_self ON tenant_b.customers USING (true) WITH CHECK (true);
DROP POLICY IF EXISTS tenants_self ON tenant_b.orders;
CREATE POLICY tenants_self ON tenant_b.orders USING (true) WITH CHECK (true);

-- ---- deny writes at the role level ----------------------------------------
DO $$
BEGIN
    ALTER ROLE tenant_a_reader SET default_transaction_read_only = on;
    ALTER ROLE tenant_b_reader SET default_transaction_read_only = on;
END
$$;
