"""Tenant policy for materialized analysis templates and stored narratives."""
from smartbi.config import get_cretas_pool
from smartbi_compat.tenant import TenantType, get_tenant_type

from .schema import Domain

TEMPLATE_SCHEMA_VERSION = 2


async def materialization_tenant_type(factory_id: str) -> TenantType:
    pool = await get_cretas_pool()
    if pool is None:
        raise RuntimeError("Cannot resolve materialization tenant type without the app database")
    async with pool.acquire() as conn:
        return await get_tenant_type(factory_id, conn)


def template_domain(tenant_type: TenantType) -> Domain:
    return Domain.RESTAURANT if tenant_type.is_restaurant_tenant else Domain.UNKNOWN


def is_current_template_narrative(tenant_type: TenantType, domain: str, schema_version: int | None) -> bool:
    expected = template_domain(tenant_type)
    # Existing restaurant narratives already used the correct prompt and template policy.
    return domain == expected.value and (
        expected is Domain.RESTAURANT or (schema_version or 0) >= TEMPLATE_SCHEMA_VERSION
    )
