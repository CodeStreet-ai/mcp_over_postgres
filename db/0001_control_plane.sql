-- Control plane: the single, app-wide schema the server reads to map an API key
-- to a tenant + its read-only role + data schema. See SPEC.md section 4.1.

CREATE SCHEMA IF NOT EXISTS mcp;

CREATE TABLE IF NOT EXISTS mcp.mcp_tenants (
    tenant_id       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name            text NOT NULL,
    role_name       text NOT NULL UNIQUE,
    schema_name     text NOT NULL UNIQUE,
    status          text NOT NULL DEFAULT 'active',
    default_scope   text[] NOT NULL DEFAULT '{query}',
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS mcp.mcp_api_keys (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id    uuid NOT NULL REFERENCES mcp.mcp_tenants(tenant_id) ON DELETE CASCADE,
    key_hash     text NOT NULL UNIQUE,
    prefix       text,
    scopes       text[] NOT NULL DEFAULT '{query}',
    label        text,
    last_used_at timestamptz,
    expires_at   timestamptz,
    disabled     boolean NOT NULL DEFAULT false,
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS mcp_api_keys_tenant_idx
    ON mcp.mcp_api_keys (tenant_id);
CREATE INDEX IF NOT EXISTS mcp_api_keys_hash_idx
    ON mcp.mcp_api_keys (key_hash);

CREATE TABLE IF NOT EXISTS mcp.mcp_audit (
    id        bigserial PRIMARY KEY,
    at        timestamptz NOT NULL DEFAULT now(),
    tenant_id uuid,
    client_id text,
    tool      text,
    detail    jsonb,
    ok        boolean,
    error     text
);

CREATE INDEX IF NOT EXISTS mcp_audit_tenant_idx
    ON mcp.mcp_audit (tenant_id, at DESC);
