"""External API integration adapters and dispatchers."""

from app.integrations.external_query_forwarder import (
    CustomerInfo,
    ExternalQueryAdapter,
    ExternalQueryDispatcher,
    ExternalQueryPayload,
    ForwardResult,
    HttpExternalQueryAdapter,
    QueryDetails,
    compute_hmac_signature,
    get_external_query_dispatcher,
)

__all__ = [
    "CustomerInfo",
    "ExternalQueryAdapter",
    "ExternalQueryDispatcher",
    "ExternalQueryPayload",
    "ForwardResult",
    "HttpExternalQueryAdapter",
    "QueryDetails",
    "compute_hmac_signature",
    "get_external_query_dispatcher",
]
