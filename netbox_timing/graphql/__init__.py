"""GraphQL API of netbox-timing; NetBox reads ``schema`` from this package."""

from .schema import schema

__all__ = ["schema"]
