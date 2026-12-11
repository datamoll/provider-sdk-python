from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, Generic, Literal, Required, TypedDict, TypeVar

from .models import (
    DisputeEvidence,
    ProviderBalanceResponse,
    ProviderCatalogResponse,
    ProviderCategoriesResponse,
    ProviderDisputeListResponse,
    ProviderDisputeResponse,
    ProviderOrderListResponse,
    ProviderOrderResponse,
    ProviderOrderSummary,
    ProviderProduct,
    ProviderTransactionListResponse,
    ProviderTransactionResponse,
)

DatamollLanguage = Literal["ru", "en", "vi", "zh"]
QueryValue = str | int | float | bool | None
MaybeAwaitable = Awaitable[None] | None

TData = TypeVar("TData")
TPage = TypeVar("TPage", bound=Mapping[str, Any])
TItem = TypeVar("TItem")


@dataclass(frozen=True)
class DatamollRateLimitInfo:
    limit: str | None
    remaining: str | None
    reset: str | None
    retry_after: str | None


@dataclass(frozen=True)
class DatamollRateLimitEvent:
    reason: Literal["retry-after", "reset"]
    delay: float
    attempt: int
    request_id: str | None
    rate_limit: DatamollRateLimitInfo | None
    error: BaseException | None = None


@dataclass(frozen=True)
class DatamollApiResponse(Generic[TData]):
    data: TData
    status_code: int
    request_id: str | None
    rate_limit: DatamollRateLimitInfo

    @property
    def status(self) -> int:
        return self.status_code


@dataclass(frozen=True)
class RequestOptions:
    idempotency_key: str | None = None
    request_id: str | None = None
    timeout: float | None = None
    headers: Mapping[str, str] | None = None


@dataclass(frozen=True)
class CreateOrderWithRecoveryOptions(RequestOptions):
    max_attempts: int = 2
    retry_delay: float = 0.5
    lookup_delay: float = 0.0
    lookup_after_failure: bool = True
    processing_timeout: float = 60.0
    processing_interval: float = 3.0
    processing_max_attempts: int | None = None
    sleep: Callable[[float], Awaitable[None]] | None = None


@dataclass(frozen=True)
class WaitForOrderOptions(RequestOptions):
    total_timeout: float = 60.0
    interval: float = 3.0
    max_attempts: int | None = None
    is_ready: Callable[[ProviderOrderResponse], bool] | None = None
    sleep: Callable[[float], Awaitable[None]] | None = None


@dataclass(frozen=True)
class PollOptions(Generic[TPage, TItem], RequestOptions):
    max_cycles: int = 1
    max_pages_per_cycle: int = 1000
    interval: float = 0.0
    sleep: Callable[[float], Awaitable[None]] | None = None
    on_page: Callable[[DatamollApiResponse[TPage]], MaybeAwaitable] | None = None
    on_item: Callable[[TItem, DatamollApiResponse[TPage]], MaybeAwaitable] | None = None
    respect_rate_limit: bool = True
    max_rate_limit_retries: int = 3
    max_rate_limit_sleep: float = 60.0
    rate_limit_min_remaining: int = 0
    on_checkpoint: (
        Callable[[DatamollPollResult, DatamollApiResponse[TPage]], MaybeAwaitable]
        | None
    ) = None
    on_rate_limit: Callable[[DatamollRateLimitEvent], MaybeAwaitable] | None = None


@dataclass
class DatamollPollResult:
    started_at: str = ""
    finished_at: str | None = None
    cycles: int = 0
    pages: int = 0
    items: int = 0
    last_request_id: str | None = None
    next_after_id: int | None = None
    stopped_reason: Literal["completed", "aborted"] | None = None
    rate_limit_retries: int = 0
    rate_limit_sleeps: int = 0
    rate_limit_sleep: float = 0.0


class ListCategoriesParams(TypedDict, total=False):
    language: str


class ListCatalogParams(TypedDict, total=False):
    limit: int
    after_id: int
    category_id: int
    updated_since: str
    only_in_stock: bool
    language: str
    description: Literal["full", "product"]


class GetProductParams(TypedDict, total=False):
    language: str
    description: Literal["full", "product"]


class ListOrdersParams(TypedDict, total=False):
    limit: int
    after_id: int
    status: str
    product_id: int
    external_order_id: str
    created_from: str
    created_to: str


class ListTransactionsParams(TypedDict, total=False):
    limit: int
    after_id: int
    type: str
    created_from: str
    created_to: str


class ListDisputesParams(TypedDict, total=False):
    page: int
    size: int
    status: str


class ForwardDisputeRequest(TypedDict, total=False):
    """Input of forward_dispute().

    Exactly one of order_id / external_order_id. `lines` is required: None
    disputes the whole order. No other keys are accepted.
    """

    ticket_id: Required[str]
    reason: Required[str]
    external_order_id: str
    order_id: int
    lines: Required[list[str] | tuple[str, ...] | None]
    # Up to 3 screenshots, each from dispute_evidence().
    evidence: list[DisputeEvidence] | None


@dataclass(frozen=True)
class DatamollDisputeEvidenceFile:
    """A downloaded dispute screenshot: show it only as a picture, never as HTML."""

    # image/png, image/jpeg or image/webp, checked against the file itself.
    content_type: str
    content: bytes


@dataclass(frozen=True)
class DatamollDisputeOrder:
    """The Datamoll order a forward_dispute() call read."""

    order_id: int | None
    external_order_id: str | None
    created_at: str | None


@dataclass(frozen=True)
class DatamollDisputeForwardLine:
    """One submitted line and what forward_dispute() did with it.

    `dispute_id` is the Datamoll dispute holding the line when known: this
    ticket's for `forwarded`, another one's for `already_disputed` and
    `already_refunded`.
    """

    line: str
    status: str
    dispute_id: int | None


@dataclass(frozen=True)
class DatamollDisputeForwardResult:
    """What forward_dispute() did with a buyer complaint.

    `lines` repeats the lines it was given (or, for a whole-order dispute, the
    order's lines): they are credentials, so keep them out of logs.
    """

    # At least one new Datamoll dispute was opened by this call.
    OPENED: ClassVar[str] = "opened"
    # Nothing new: the lines already sit in disputes of this ticket.
    ALREADY_OPEN: ClassVar[str] = "already_open"
    # Every matched line was refused: disputed or refunded elsewhere, or not accepted.
    NOT_FORWARDED: ClassVar[str] = "not_forwarded"
    # None of the lines belongs to this Datamoll order; nothing was sent.
    NO_MATCHING_LINES: ClassVar[str] = "no_matching_lines"
    # More than 24 hours passed since the order; lines forwarded in time stay `forwarded`.
    WINDOW_EXPIRED: ClassVar[str] = "window_expired"
    # Datamoll has no such order for this partner.
    ORDER_NOT_FOUND: ClassVar[str] = "order_not_found"
    # The order was not delivered, or Datamoll already cancelled or refunded it.
    ORDER_NOT_DELIVERED: ClassVar[str] = "order_not_delivered"

    LINE_FORWARDED: ClassVar[str] = "forwarded"
    LINE_NOT_IN_ORDER: ClassVar[str] = "not_in_order"
    LINE_AMBIGUOUS: ClassVar[str] = "ambiguous"
    LINE_DUPLICATE: ClassVar[str] = "duplicate_line"
    LINE_ALREADY_DISPUTED: ClassVar[str] = "already_disputed"
    LINE_ALREADY_REFUNDED: ClassVar[str] = "already_refunded"
    LINE_NOT_ACCEPTED: ClassVar[str] = "not_accepted"
    LINE_WINDOW_EXPIRED: ClassVar[str] = "window_expired"

    outcome: str
    # Datamoll disputes of this ticket that hold its forwarded lines, opened now or before.
    disputes: list[ProviderDisputeResponse]
    # One row per submitted line, in the order given (blank lines dropped).
    lines: list[DatamollDisputeForwardLine]
    order: DatamollDisputeOrder | None
    deadline_at: str | None
    request_ids: list[str]

    def is_forwarded(self) -> bool:
        """True when Datamoll holds a dispute for at least one of the lines."""
        return self.outcome in (self.OPENED, self.ALREADY_OPEN)

    def dispute_ids(self) -> list[int]:
        return [
            dispute["id"]
            for dispute in self.disputes
            if isinstance(dispute.get("id"), int)
            and not isinstance(dispute.get("id"), bool)
        ]

    def lines_with_status(self, status: str) -> list[str]:
        """Lines with the given status, for example LINE_NOT_IN_ORDER."""
        return [row.line for row in self.lines if row.status == status]


@dataclass(frozen=True)
class DatamollDisputeRefreshResult:
    """Current state of the disputes a partner tracks, from refresh_disputes()."""

    # Disputes Datamoll has decided (`resolved` or `rejected`), keyed by id.
    final: dict[int, ProviderDisputeResponse]
    # Disputes still `pending`, keyed by id.
    pending: dict[int, ProviderDisputeResponse]
    # Ids Datamoll does not list for this partner.
    missing: list[int]
    # Ids not reached before the page limit; refresh them again later.
    unchecked: list[int]
    request_ids: list[str]


@dataclass(frozen=True)
class DatamollDisputeLineOutcome:
    """What Datamoll decided for one forwarded line, from dispute_line_outcomes().

    status: `refunded`, `rejected`, `pending`, or `unknown` when the line is not
    in the dispute (or two items share its 140-character preview).
    `refund_amount` is what Datamoll credited for the line, as a decimal string.
    """

    line: str
    status: str
    refund_amount: str
    item_id: int | None


BalanceResponse = DatamollApiResponse[ProviderBalanceResponse]
CategoryListResponse = DatamollApiResponse[ProviderCategoriesResponse]
CatalogResponse = DatamollApiResponse[ProviderCatalogResponse]
ProductResponse = DatamollApiResponse[ProviderProduct]
OrderResponse = DatamollApiResponse[ProviderOrderResponse]
OrderListResponse = DatamollApiResponse[ProviderOrderListResponse]
TransactionListResponse = DatamollApiResponse[ProviderTransactionListResponse]
DisputeResponse = DatamollApiResponse[ProviderDisputeResponse]
DisputeListResponse = DatamollApiResponse[ProviderDisputeListResponse]

CatalogPollOptions = PollOptions[ProviderCatalogResponse, ProviderProduct]
OrderPollOptions = PollOptions[ProviderOrderListResponse, ProviderOrderSummary]
TransactionPollOptions = PollOptions[
    ProviderTransactionListResponse, ProviderTransactionResponse
]
