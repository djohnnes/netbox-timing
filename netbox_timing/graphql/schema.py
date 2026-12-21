"""GraphQL query types of netbox-timing.

NetBox merges every class listed in ``schema`` into its own query type; the list is
empty until the first model exists.
"""

schema: list[type] = []
