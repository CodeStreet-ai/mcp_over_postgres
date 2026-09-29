"""Per-customer API-key authentication backed by the control-plane registry.

A valid API key maps to a tenant and a set of scopes. The verifier is an async
subclass of FastMCP TokenVerifier: it looks the key up in mcp.mcp_api_keys on every
request, so no session store is needed. The resulting AccessToken claims carry the
tenant, the read-only role, the data schema, and the scopes, which the query layer
reads to scope every query.
"""

from __future__ import annotations


from fastmcp.server.auth import AccessToken, TokenVerifier

from .config import get_settings
from .pool import get_pool
from .registry import get_tenant, resolve_by_key, touch_key


class TenantKeyTokenVerifier(TokenVerifier):
    """Validate a bearer API key and return an AccessToken with tenant claims."""
    
    def __init__(self, base_url=None, required_scopes=None):
        super().__init__(base_url=base_url, required_scopes=required_scopes or ["query"])
    
    async def verify_token(self, token):
        record = await resolve_by_key(get_pool(), token)
        if record is None or not record.is_usable():
            return None
        tenant = await get_tenant(get_pool(), record.tenant_id)
        if tenant is None or tenant.status != "active":
            return None
        await touch_key(get_pool(), record.id)
        scopes = list(record.scopes)
        required = self.required_scopes or []
        if not all(sc in scopes for sc in required):
            return None
        tenant_id = str(tenant.tenant_id)
        claims = {
             "tenant_id": tenant_id,
             "tenant_name": tenant.name,
             "role_name": tenant.role_name,
             "schema_name": tenant.schema_name,
             "label": record.label,
             "scopes": scopes,
         }
        return AccessToken(
            token=token,
            client_id=tenant_id,
            scopes=scopes,
            subject=tenant_id,
            claims=claims,
         )
