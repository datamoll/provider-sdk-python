from __future__ import annotations

# This file was auto-generated from Datamoll External OpenAPI.
# Do not edit by hand; run `python scripts/generate_models.py`.
from typing import Any, Literal, TypeAlias

from typing_extensions import NotRequired, Required, TypedDict

DecimalString: TypeAlias = str


class ErrorObject(TypedDict, total=False):
    code: Required[str]
    message: Required[str]
    details: NotRequired[dict[str, Any] | None]


class ErrorEnvelope(TypedDict, total=False):
    error: Required[ErrorObject]


class ValidationErrorItem(TypedDict, total=False):
    loc: Required[list[str | int]]
    msg: Required[str]
    type: Required[str]


class ValidationErrorEnvelope(TypedDict, total=False):
    error: Required[dict[str, Any]]


class ProviderBalanceResponse(TypedDict, total=False):
    partner_id: Required[int]
    balance: Required[DecimalString]
    total_balance: Required[DecimalString]
    held_balance: Required[DecimalString]
    active_holds_count: Required[int]
    credit_limit: Required[DecimalString]
    available_balance: Required[DecimalString]
    currency: Required[str]


class ProviderCategory(TypedDict, total=False):
    category_id: Required[int]
    name: Required[str]
    slug: Required[str]
    parent_id: Required[int | None]
    parent_name: NotRequired[str | None]
    description: Required[str | None]
    icon: Required[str | None]
    sort_order: Required[int]
    product_count: Required[int]


class ProviderCategoriesResponse(TypedDict, total=False):
    partner_id: Required[int]
    items: Required[list[ProviderCategory]]


class ProviderProduct(TypedDict, total=False):
    product_id: Required[int]
    name: Required[str]
    price: Required[DecimalString]
    currency: Required[str]
    stock: Required[int]
    min_order: Required[int]
    max_order: Required[int | None]
    category_id: Required[int | None]
    category_name: Required[str | None]
    description: Required[str | None]
    faq: NotRequired[str | None]
    rules: NotRequired[str | None]
    refund_policy: NotRequired[str | None]
    country: Required[str | None]
    image_url: Required[str | None]
    content_language: Required[str]
    available_languages: Required[list[str]]
    fallback_applied: Required[bool]
    updated_at: Required[str | None]
    telegram_login_code: NotRequired[bool]
    telegram_order_archive: NotRequired[bool]


class ProviderCatalogResponse(TypedDict, total=False):
    partner_id: Required[int]
    items: Required[list[ProviderProduct]]
    limit: Required[int]
    has_more: Required[bool]
    next_after_id: Required[int | None]
    only_in_stock: Required[bool]
    category_id: Required[int | None]
    updated_since: Required[str | None]


class ProviderOrderRequest(TypedDict, total=False):
    product_id: Required[int]
    quantity: Required[int]
    external_order_id: NotRequired[str | None]
    archive: NotRequired[bool | None]
    archive_fallback: NotRequired[bool | None]


class ProviderOrderResponse(TypedDict, total=False):
    order_id: Required[int]
    external_order_id: Required[str | None]
    status: Required[str]
    payment_status: Required[str]
    product_id: Required[int]
    quantity: Required[int]
    unit_price: Required[DecimalString]
    total_amount: Required[DecimalString]
    currency: Required[str]
    items: Required[list[str]]
    created_at: Required[str | None]
    reused_existing: Required[bool]
    archive_url: NotRequired[str]


class ProviderOrderSummary(TypedDict, total=False):
    order_id: Required[int]
    external_order_id: Required[str | None]
    status: Required[str]
    payment_status: Required[str]
    product_id: Required[int]
    quantity: Required[int]
    unit_price: Required[DecimalString]
    total_amount: Required[DecimalString]
    currency: Required[str]
    created_at: Required[str | None]


class ProviderOrderListResponse(TypedDict, total=False):
    partner_id: Required[int]
    items: Required[list[ProviderOrderSummary]]
    limit: Required[int]
    has_more: Required[bool]
    next_after_id: Required[int | None]
    after_id: Required[int | None]
    status: Required[str | None]
    product_id: Required[int | None]
    external_order_id: Required[str | None]
    created_from: Required[str | None]
    created_to: Required[str | None]


class ProviderTransactionResponse(TypedDict, total=False):
    id: Required[int]
    type: Required[Literal["purchase", "credit", "debit", "dispute_refund"]]
    amount: Required[DecimalString]
    balance_after: Required[DecimalString]
    currency: Required[str]
    product_id: Required[int | None]
    product_name: Required[str | None]
    quantity: Required[int | None]
    reference_id: Required[str | None]
    order_id: Required[int | None]
    external_order_id: Required[str | None]
    description: Required[str | None]
    created_by: Required[str | None]
    created_at: Required[str]


class ProviderTransactionListResponse(TypedDict, total=False):
    partner_id: Required[int]
    items: Required[list[ProviderTransactionResponse]]
    limit: Required[int]
    has_more: Required[bool]
    next_after_id: Required[int | None]
    after_id: Required[int | None]
    type: Required[str | None]
    created_from: Required[str | None]
    created_to: Required[str | None]


class ProviderLoginCodeAccount(TypedDict, total=False):
    phone: Required[str]
    status: Required[Literal["available", "used", "unavailable"]]
    available_until: NotRequired[str | None]


class ProviderLoginCodeOrderResponse(TypedDict, total=False):
    order_id: Required[int]
    external_order_id: NotRequired[str | None]
    available_until: NotRequired[str | None]
    accounts: Required[list[ProviderLoginCodeAccount]]


class ProviderLoginCodePrepareRequest(TypedDict, total=False):
    order_id: NotRequired[int | None]
    external_order_id: NotRequired[str | None]
    phone: Required[str]


class ProviderLoginCodePrepareResponse(TypedDict, total=False):
    status: Required[Literal["prepared"]]
    request_id: Required[str]
    expires_at: NotRequired[str | None]
    reused: Required[bool]


class ProviderLoginCodeCollectRequest(TypedDict, total=False):
    request_id: Required[str]


class ProviderLoginCodeCollectResponse(TypedDict, total=False):
    status: Required[Literal["pending", "timeout", "delivered", "expired"]]
    code: NotRequired[str | None]
    password: NotRequired[str | None]
    has_2fa: NotRequired[bool | None]
    replayed: NotRequired[bool | None]


class ProviderDisputeCreateRequest(TypedDict, total=False):
    order_id: NotRequired[int | None]
    external_order_id: NotRequired[str | None]
    external_dispute_id: NotRequired[str | None]
    reason: Required[str]
    items: NotRequired[list[str] | None]
    evidence: NotRequired[list[DisputeEvidence] | None]


class DisputeEvidence(TypedDict, total=False):
    content_type: Required[str]
    data: Required[str]


class ProviderDisputeItemResponse(TypedDict, total=False):
    id: Required[int]
    product_id: Required[int | None]
    status: Required[Literal["pending", "refunded", "rejected"]]
    resolution: Required[Literal["refund", "reject", None]]
    partner_refund_amount: Required[DecimalString]
    submitted_preview: Required[str | None]
    created_at: Required[str | None]
    resolved_at: Required[str | None]


class ProviderDisputeResponse(TypedDict, total=False):
    id: Required[int]
    channel_id: Required[int]
    partner_name: Required[str | None]
    order_id: Required[int]
    external_order_id: Required[str | None]
    external_dispute_id: Required[str | None]
    product_id: Required[int | None]
    product_name: Required[str | None]
    status: Required[Literal["pending", "resolved", "rejected"]]
    resolution: Required[Literal["refund", "reject", None]]
    reason: Required[str]
    admin_reason: Required[str | None]
    requested_count: Required[int]
    matched_count: Required[int]
    refund_amount: Required[DecimalString]
    created_at: Required[str | None]
    resolved_at: Required[str | None]
    reused_existing: Required[bool]
    evidence_count: NotRequired[int]
    reply_evidence_count: NotRequired[int]
    items: Required[list[ProviderDisputeItemResponse]]


class ProviderDisputeListResponse(TypedDict, total=False):
    items: Required[list[ProviderDisputeResponse]]
    total: Required[int]
    page: Required[int]
    size: Required[int]


__all__ = [
    "DecimalString",
    "ErrorObject",
    "ErrorEnvelope",
    "ValidationErrorItem",
    "ValidationErrorEnvelope",
    "ProviderBalanceResponse",
    "ProviderCategory",
    "ProviderCategoriesResponse",
    "ProviderProduct",
    "ProviderCatalogResponse",
    "ProviderOrderRequest",
    "ProviderOrderResponse",
    "ProviderOrderSummary",
    "ProviderOrderListResponse",
    "ProviderTransactionResponse",
    "ProviderTransactionListResponse",
    "ProviderLoginCodeAccount",
    "ProviderLoginCodeOrderResponse",
    "ProviderLoginCodePrepareRequest",
    "ProviderLoginCodePrepareResponse",
    "ProviderLoginCodeCollectRequest",
    "ProviderLoginCodeCollectResponse",
    "ProviderDisputeCreateRequest",
    "DisputeEvidence",
    "ProviderDisputeItemResponse",
    "ProviderDisputeResponse",
    "ProviderDisputeListResponse",
]
