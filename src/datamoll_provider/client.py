from __future__ import annotations

import asyncio
import inspect
import json
import math
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, NamedTuple, TypeVar, cast
from urllib.parse import quote, urlparse

import httpx
from pydantic import TypeAdapter, ValidationError

from . import _dispute_lines, _evidence
from ._version import __version__
from .disputes import is_dispute_final
from .errors import (
    DatamollApiError,
    get_datamoll_retry_after_seconds,
    is_retryable_datamoll_error,
)
from .models import (
    ProviderBalanceResponse,
    ProviderCatalogResponse,
    ProviderCategoriesResponse,
    ProviderDisputeCreateRequest,
    ProviderDisputeListResponse,
    ProviderDisputeResponse,
    ProviderOrderListResponse,
    ProviderOrderRequest,
    ProviderOrderResponse,
    ProviderProduct,
    ProviderTransactionListResponse,
)
from .types import (
    BalanceResponse,
    CatalogPollOptions,
    CatalogResponse,
    CategoryListResponse,
    CreateOrderWithRecoveryOptions,
    DatamollApiResponse,
    DatamollDisputeEvidenceFile,
    DatamollDisputeForwardLine,
    DatamollDisputeForwardResult,
    DatamollDisputeOrder,
    DatamollDisputeRefreshResult,
    DatamollLanguage,
    DatamollPollResult,
    DatamollRateLimitEvent,
    DatamollRateLimitInfo,
    DisputeListResponse,
    DisputeResponse,
    ForwardDisputeRequest,
    GetProductParams,
    ListCatalogParams,
    ListCategoriesParams,
    ListDisputesParams,
    ListOrdersParams,
    ListTransactionsParams,
    MaybeAwaitable,
    OrderListResponse,
    OrderPollOptions,
    OrderResponse,
    ProductResponse,
    QueryValue,
    RequestOptions,
    TransactionListResponse,
    TransactionPollOptions,
    WaitForOrderOptions,
)

DEFAULT_BASE_URL = "https://datamollcore.com/api/v1/provider"
DEFAULT_TIMEOUT = 30.0
DEFAULT_USER_AGENT = f"datamoll-provider-sdk-python/{__version__}"
DEFAULT_MAX_PAGES_PER_CYCLE = 1_000
DEFAULT_MAX_RATE_LIMIT_RETRIES = 3
DEFAULT_MAX_RATE_LIMIT_SLEEP = 60.0
DEFAULT_RATE_LIMIT_RETRY_DELAY = 60.0
# Datamoll accepts disputes for 24 hours after delivery.
DISPUTE_WINDOW_SECONDS = 86_400
# Clock skew allowance: only an order older than this is refused locally.
DISPUTE_WINDOW_GRACE_SECONDS = 300
DISPUTE_PAGE_SIZE = 100
# Pages of the dispute list read to find the disputes of one order.
DISPUTE_LIST_MAX_PAGES = 10
# Lines Datamoll accepts in one dispute.
DISPUTE_MAX_ITEMS = 1_000
# Encoded lines per request, under the API's 256 KiB request body limit.
DISPUTE_MAX_ITEM_BYTES = 196_608
# Lines one forward_dispute() call takes.
FORWARD_MAX_LINES = 10_000
# Longest credential line Datamoll accepts, in UTF-8 bytes.
DISPUTE_LINE_MAX_BYTES = 65_536
DISPUTE_REASON_MAX_CHARACTERS = 5_000
DISPUTE_TICKET_MAX_BYTES = 200
# Keys forward_dispute() takes; `lines` is required (None: the whole order).
FORWARD_DISPUTE_KEYS = frozenset(
    {"ticket_id", "external_order_id", "order_id", "reason", "lines", "evidence"}
)
LANGUAGES = {"ru", "en", "vi", "zh"}
PROTECTED_HEADERS = {
    "accept",
    "content-type",
    "host",
    "idempotency-key",
    "user-agent",
    "x-provider-key",
    "x-request-id",
}
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")
# What httpx can send as a header value: printable ASCII with spaces or tabs
# only between characters. It refuses line breaks, NUL and leading or trailing
# spaces with an error the SDK would report as a retryable network_error, and
# servers answer 400 to other control characters.
_HEADER_VALUE_RE = re.compile(r"(?:[\x21-\x7e](?:[\t\x20-\x7e]*[\x21-\x7e])?)?")
_TICKET_ID_RE = re.compile(r"[\x21-\x7e](?:[\x20-\x7e]*[\x21-\x7e])?")

TPage = TypeVar("TPage", bound=Mapping[str, Any])
TItem = TypeVar("TItem")
_TYPE_ADAPTERS: dict[Any, TypeAdapter] = {}


class DatamollProviderClient:
    def __init__(
        self,
        *,
        api_key: str | None = None,
        api_secret: str | None = None,
        provider_key: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        user_agent: str = DEFAULT_USER_AGENT,
        default_language: DatamollLanguage | None = None,
        allow_insecure_http: bool = False,
        http_client: httpx.AsyncClient | None = None,
        validate_requests: bool = True,
        validate_responses: bool = True,
    ) -> None:
        self.base_url = _normalize_base_url(base_url, allow_insecure_http)
        self.provider_key = _resolve_provider_key(
            api_key=api_key,
            api_secret=api_secret,
            provider_key=provider_key,
        )
        _require_ascii_header_value(
            self.provider_key,
            "provider_key" if provider_key is not None else "api_key/api_secret",
            "X-Provider-Key",
        )
        self.timeout = _positive_finite_number(timeout, "timeout")
        self.user_agent = _require_non_empty_string(user_agent, "user_agent")
        _require_ascii_header_value(self.user_agent, "user_agent", "User-Agent")
        self.default_language = _normalize_language(default_language)
        self.validate_requests = validate_requests
        self.validate_responses = validate_responses
        self._client = http_client or httpx.AsyncClient()
        self._owns_client = http_client is None

    async def __aenter__(self) -> DatamollProviderClient:
        return self

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def get_balance(
        self, options: RequestOptions | None = None
    ) -> BalanceResponse:
        return await self._request(
            "GET", "/balance", options=options, response_model=ProviderBalanceResponse
        )

    async def list_categories(
        self,
        params: ListCategoriesParams | None = None,
        options: RequestOptions | None = None,
    ) -> CategoryListResponse:
        return await self._request(
            "GET",
            "/categories",
            query=_with_default_language(params, self.default_language),
            options=options,
            response_model=ProviderCategoriesResponse,
        )

    async def list_catalog(
        self,
        params: ListCatalogParams | None = None,
        options: RequestOptions | None = None,
    ) -> CatalogResponse:
        return await self._request(
            "GET",
            "/catalog",
            query=_with_default_language(params, self.default_language),
            options=options,
            response_model=ProviderCatalogResponse,
        )

    async def get_product(
        self,
        product_id: int,
        params: GetProductParams | None = None,
        options: RequestOptions | None = None,
    ) -> ProductResponse:
        product_id = _positive_int(product_id, "product_id")

        return await self._request(
            "GET",
            f"/products/{quote(str(product_id), safe='')}",
            query=_with_default_language(params, self.default_language),
            options=options,
            response_model=ProviderProduct,
        )

    async def list_orders(
        self,
        params: ListOrdersParams | None = None,
        options: RequestOptions | None = None,
    ) -> OrderListResponse:
        return await self._request(
            "GET",
            "/orders",
            query=params,
            options=options,
            response_model=ProviderOrderListResponse,
        )

    async def create_order(
        self,
        data: ProviderOrderRequest,
        options: RequestOptions | None = None,
    ) -> OrderResponse:
        data = self._validate_request_payload(data, ProviderOrderRequest)
        _validate_order_payload(data)
        idempotency_key = options.idempotency_key if options else None
        if idempotency_key is None:
            idempotency_key = data.get("external_order_id") or None
            _require_ascii_header_value(
                idempotency_key, "external_order_id", "Idempotency-Key"
            )

        return await self._request(
            "POST",
            "/orders",
            body=data,
            options=_replace_idempotency_key(options, idempotency_key),
            response_model=ProviderOrderResponse,
        )

    async def create_order_with_recovery(
        self,
        data: ProviderOrderRequest,
        options: CreateOrderWithRecoveryOptions | None = None,
    ) -> OrderResponse:
        """Creates an order and returns it only once it is delivered.

        HTTP 202 `order_processing`, and a lookup that finds the order still
        processing, are waited out for up to `processing_timeout` seconds.

        Errors fall into two groups; `is_retryable_datamoll_error()` tells them
        apart:

        - retryable (`wait_timeout`, `order_manual_review`, network errors,
          5xx): the order may still complete. Keep the local order pending and
          call this method again later with the same `external_order_id`;
        - not retryable: final for this `external_order_id`. Nothing was
          charged for it (except `idempotency_mismatch`, an integration error).
          A new purchase, for example after a top-up, needs a new
          `external_order_id`.

        An order Datamoll cancelled or refunded is raised as
        `order_not_delivered` rather than returned.
        """
        data = self._validate_request_payload(data, ProviderOrderRequest)
        _validate_order_payload(data)
        options = options or CreateOrderWithRecoveryOptions()
        external_order_id = _require_non_empty_string(
            data.get("external_order_id"), "external_order_id"
        )
        _assert_external_order_id_addressable(external_order_id)
        if options.idempotency_key:
            _require_ascii_header_value(
                options.idempotency_key, "idempotency_key", "Idempotency-Key"
            )
        else:
            _require_ascii_header_value(
                external_order_id, "external_order_id", "Idempotency-Key"
            )
        max_attempts = _positive_int(options.max_attempts, "max_attempts")
        retry_delay = _non_negative_number(options.retry_delay, "retry_delay")
        lookup_delay = _non_negative_number(options.lookup_delay, "lookup_delay")
        processing_options = WaitForOrderOptions(
            request_id=options.request_id,
            timeout=options.timeout,
            headers=options.headers,
            total_timeout=_non_negative_number(
                options.processing_timeout, "processing_timeout"
            ),
            interval=_non_negative_number(
                options.processing_interval, "processing_interval"
            ),
            max_attempts=(
                None
                if options.processing_max_attempts is None
                else _positive_int(
                    options.processing_max_attempts, "processing_max_attempts"
                )
            ),
            sleep=options.sleep,
        )
        sleep = options.sleep or asyncio.sleep
        locator = {"external_order_id": external_order_id}
        payload = {**data, "external_order_id": external_order_id}
        last_error: DatamollApiError | None = None

        for attempt in range(1, max_attempts + 1):
            response: OrderResponse | None = None
            processing: DatamollApiError | None = None
            try:
                response = await self.create_order(
                    payload,
                    _base_request_options(
                        options,
                        idempotency_key=options.idempotency_key or external_order_id,
                    ),
                )
            except DatamollApiError as error:
                if _is_order_processing_error(error):
                    processing = error
                elif _is_order_stalled_error(error) or not is_retryable_datamoll_error(
                    error
                ):
                    raise
                else:
                    last_error = error

            if processing is not None:
                return _require_delivered(
                    await self._wait_until_order_ready(
                        locator, processing_options, processing
                    )
                )
            if response is not None:
                return _require_delivered(
                    await self._final_order_or_wait(
                        locator, processing_options, response
                    )
                )

            # A rate-limited POST never reached the purchase, so a lookup would
            # only spend quota.
            if options.lookup_after_failure and not _is_rate_limited_error(last_error):
                await _pause(lookup_delay, sleep)

                recovered: OrderResponse | None = None
                try:
                    recovered = await self.get_order_by_external_id(
                        external_order_id, _base_request_options(options)
                    )
                except DatamollApiError as error:
                    if _is_order_processing_error(error):
                        processing = error
                    elif _is_order_stalled_error(error) or (
                        not _is_order_not_found_error(error)
                        and not is_retryable_datamoll_error(error)
                    ):
                        raise

                if processing is not None:
                    return _require_delivered(
                        await self._wait_until_order_ready(
                            locator, processing_options, processing
                        )
                    )
                if recovered is not None:
                    return _require_delivered(
                        await self._final_order_or_wait(
                            locator, processing_options, recovered
                        )
                    )

            if attempt < max_attempts:
                await _pause(_retry_delay_seconds(last_error, retry_delay), sleep)

        if last_error is not None:
            raise last_error

        raise DatamollApiError(
            status_code=0,
            code="recovery_failed",
            message="Datamoll order recovery failed without an API error",
            request_id=None,
        )

    async def get_order(
        self, order_id: int, options: RequestOptions | None = None
    ) -> OrderResponse:
        order_id = _positive_int(order_id, "order_id")

        return await self._request(
            "GET",
            f"/orders/{quote(str(order_id), safe='')}",
            options=options,
            response_model=ProviderOrderResponse,
        )

    async def get_order_by_external_id(
        self,
        external_order_id: str,
        options: RequestOptions | None = None,
    ) -> OrderResponse:
        external_order_id = _require_non_empty_string(
            external_order_id, "external_order_id"
        )
        _assert_external_order_id_addressable(external_order_id)

        return await self._request(
            "GET",
            f"/orders/by-external-id/{quote(external_order_id, safe='')}",
            options=options,
            response_model=ProviderOrderResponse,
        )

    async def get_order_by_idempotency(
        self,
        idempotency_key: str,
        options: RequestOptions | None = None,
    ) -> OrderResponse:
        idempotency_key = _require_non_empty_string(idempotency_key, "idempotency_key")

        return await self._request(
            "GET",
            "/orders/by-idempotency",
            query={"idempotency_key": idempotency_key},
            options=options,
            response_model=ProviderOrderResponse,
        )

    async def list_transactions(
        self,
        params: ListTransactionsParams | None = None,
        options: RequestOptions | None = None,
    ) -> TransactionListResponse:
        return await self._request(
            "GET",
            "/transactions",
            query=params,
            options=options,
            response_model=ProviderTransactionListResponse,
        )

    async def create_dispute(
        self,
        data: ProviderDisputeCreateRequest,
        options: RequestOptions | None = None,
    ) -> DisputeResponse:
        # Screenshots first, as given: the model check below drops unknown keys.
        if isinstance(data, Mapping):
            _check_dispute_evidence(data.get("evidence"))
        data = self._validate_request_payload(data, ProviderDisputeCreateRequest)
        _validate_dispute_payload(data)
        idempotency_key = options.idempotency_key if options else None
        if idempotency_key is None:
            idempotency_key = data.get("external_dispute_id") or None
            _require_ascii_header_value(
                idempotency_key, "external_dispute_id", "Idempotency-Key"
            )
        if isinstance(idempotency_key, str) and _byte_length(idempotency_key) > 255:
            raise ValueError(
                "Datamoll dispute idempotency key must be at most 255 bytes."
            )

        return await self._request(
            "POST",
            "/disputes",
            body=data,
            options=_replace_idempotency_key(options, idempotency_key),
            response_model=ProviderDisputeResponse,
        )

    async def list_disputes(
        self,
        params: ListDisputesParams | None = None,
        options: RequestOptions | None = None,
    ) -> DisputeListResponse:
        return await self._request(
            "GET",
            "/disputes",
            query=params,
            options=options,
            response_model=ProviderDisputeListResponse,
        )

    async def get_dispute(
        self, dispute_id: int, options: RequestOptions | None = None
    ) -> DisputeResponse:
        dispute_id = _positive_int(dispute_id, "dispute_id")

        return await self._request(
            "GET",
            f"/disputes/{quote(str(dispute_id), safe='')}",
            options=options,
            response_model=ProviderDisputeResponse,
        )

    async def get_dispute_evidence(
        self,
        dispute_id: int,
        position: int,
        options: RequestOptions | None = None,
    ) -> DatamollApiResponse[DatamollDisputeEvidenceFile]:
        """One of your screenshots of a dispute (`1..evidence_count`).

        Show it to buyers only as a picture, never as HTML.
        """
        return await self._read_evidence("evidence", dispute_id, position, options)

    async def get_dispute_reply_evidence(
        self,
        dispute_id: int,
        position: int,
        options: RequestOptions | None = None,
    ) -> DatamollApiResponse[DatamollDisputeEvidenceFile]:
        """One of the operator's screenshots of the decision (`1..reply_evidence_count`).

        Available while the decision's reason is shown to you (`admin_reason`
        is not null). Show it to buyers only as a picture, never as HTML.
        """
        return await self._read_evidence(
            "reply-evidence", dispute_id, position, options
        )

    async def _read_evidence(
        self,
        kind: str,
        dispute_id: int,
        position: int,
        options: RequestOptions | None,
    ) -> DatamollApiResponse[DatamollDisputeEvidenceFile]:
        dispute_id = _positive_int(dispute_id, "dispute_id")
        position = _positive_int(position, "position")
        if position > _evidence.MAX_EVIDENCE:
            raise ValueError("position must be 1, 2 or 3.")

        return await self._request(
            "GET",
            f"/disputes/{quote(str(dispute_id), safe='')}/{kind}/{position}",
            options=options,
            binary=True,
        )

    async def forward_dispute(
        self,
        request: ForwardDisputeRequest,
        options: RequestOptions | None = None,
    ) -> DatamollDisputeForwardResult:
        """Forwards a buyer's complaint about Datamoll goods to Datamoll.

        One call hands a partner storefront's dispute over as one or more
        Datamoll disputes. `request` keys:

        - `ticket_id` (required): the partner's own dispute or ticket id, up to
          200 visible ASCII characters. Forwarding the same ticket again is
          safe: lines already forwarded under it come back as forwarded, with
          their dispute, and nothing is opened twice.
        - `external_order_id` or `order_id` (exactly one): the Datamoll order
          the goods came from.
        - `reason` (required): the buyer's complaint; text beyond 5000
          characters is cut off.
        - `lines` (required): the disputed credential lines as the buyer or
          the storefront has them, at most 10000. Spacing and field separators
          may differ from the delivered text; lines from other orders or
          suppliers are skipped. Pass None to dispute every line of the order.
        - `evidence` (optional): up to 3 screenshots, each built with
          `dispute_evidence()`. Every Datamoll dispute this call opens carries
          them; each request with them counts toward Datamoll's 60 disputes
          with screenshots an hour. A dispute Datamoll already has keeps its
          pictures: forwarding again never adds or replaces them.

        Other keys are refused, so a misspelled `lines` can never turn into a
        whole-order dispute. Lines that already have a Datamoll dispute or
        refund are reported instead of blocking the rest. Invalid arguments
        raise ValueError before any request. Retryable errors (network, 429,
        5xx) are raised; calling again with the same arguments continues where
        the previous call stopped. Only `timeout` and `headers` of `options`
        are used.
        """
        if not isinstance(request, Mapping):
            raise ValueError("forward_dispute request must be a mapping.")
        unknown = sorted(str(key) for key in request if key not in FORWARD_DISPUTE_KEYS)
        if unknown:
            raise ValueError(
                f"Unknown forward_dispute keys: {', '.join(unknown)}. Allowed keys: "
                "ticket_id, external_order_id, order_id, reason, lines, evidence."
            )
        if "lines" not in request:
            raise ValueError(
                "lines is required: pass a list of lines, or None to dispute the whole order"
            )
        ticket_id = _dispute_ticket_id(request.get("ticket_id"))
        reason = _dispute_reason(request.get("reason"))
        order_reference = _dispute_order_reference(request)
        lines = _forward_dispute_lines(request)
        evidence = _evidence.check_evidence(request.get("evidence"))
        read_options = RequestOptions(
            timeout=options.timeout if options else None,
            headers=options.headers if options else None,
        )

        try:
            if "order_id" in order_reference:
                order_response = await self.get_order(
                    order_reference["order_id"], read_options
                )
            else:
                order_response = await self.get_order_by_external_id(
                    order_reference["external_order_id"], read_options
                )
        except DatamollApiError as error:
            if _is_order_not_found_error(error):
                return _forward_result(
                    DatamollDisputeForwardResult.ORDER_NOT_FOUND,
                    lines or [],
                    None,
                    [error.request_id],
                )
            if (
                _is_order_processing_error(error)
                or _is_order_stalled_error(error)
                or error.code in ("order_rejected", "order_failed")
            ):
                return _forward_result(
                    DatamollDisputeForwardResult.ORDER_NOT_DELIVERED,
                    lines or [],
                    None,
                    [error.request_id],
                )
            raise

        order = order_response.data
        if not isinstance(order, Mapping):
            raise _invalid_response_error(
                "Datamoll order response must be a JSON object", order_response
            )
        order_summary = DatamollDisputeOrder(
            order_id=order.get("order_id") if _is_int(order.get("order_id")) else None,
            external_order_id=order.get("external_order_id")
            if isinstance(order.get("external_order_id"), str)
            else None,
            created_at=order.get("created_at")
            if isinstance(order.get("created_at"), str)
            else None,
        )
        # Name the order by the id Datamoll just returned: the lookup by
        # external_order_id also finds an order created with only an
        # Idempotency-Key, while POST /disputes matches external_order_id alone.
        if order_summary.order_id is not None:
            order_reference = {"order_id": order_summary.order_id}
        raw_items = order.get("items")
        order_lines = list(
            dict.fromkeys(
                item
                for item in (raw_items if isinstance(raw_items, list) else [])
                if isinstance(item, str) and item.strip()
            )
        )
        delivered = (
            order.get("status") == "fulfilled"
            and order.get("payment_status") in ("paid", None)
            and bool(order_lines)
        )
        if not delivered:
            return _forward_result(
                DatamollDisputeForwardResult.ORDER_NOT_DELIVERED,
                lines or [],
                order_summary,
                [order_response.request_id],
            )

        order_created_at = _utc_timestamp(order_summary.created_at)
        deadline_at = (
            _utc_text(order_created_at + DISPUTE_WINDOW_SECONDS)
            if order_created_at is not None
            else None
        )

        if lines is None:
            report = [
                _dispute_lines.LineMatch(line=line, status="matched", matched=line)
                for line in order_lines
            ]
        else:
            report = _dispute_lines.match(lines, order_lines)
        candidates = [row.matched for row in report if row.matched is not None]
        if not candidates:
            return DatamollDisputeForwardResult(
                outcome=DatamollDisputeForwardResult.NO_MATCHING_LINES,
                disputes=[],
                lines=[
                    DatamollDisputeForwardLine(
                        line=row.line, status=row.status, dispute_id=None
                    )
                    for row in report
                ],
                order=order_summary,
                deadline_at=deadline_at,
                request_ids=_request_id_list([order_response.request_id]),
            )

        candidates.sort()
        state = _ForwardState(
            # Past the window (with a margin for clock skew) nothing is sent.
            window_expired=order_created_at is not None
            and int(time.time())
            > order_created_at + DISPUTE_WINDOW_SECONDS + DISPUTE_WINDOW_GRACE_SECONDS,
            deadline_at=deadline_at,
            request_ids=[order_response.request_id],
            evidence=evidence or None,
        )

        # The usual case costs one request per 1000 lines.
        conflicts: list[tuple[list[str], _Conflict]] = []
        for chunk in _dispute_chunks(candidates):
            if state.window_expired:
                break
            conflict = await self._send_dispute_set(
                order_reference, ticket_id, reason, chunk, options, state
            )
            if conflict is not None and conflict.code != "dispute_window_expired":
                conflicts.append((chunk, conflict))

        # Datamoll refused some lines, or the window is over: only now is it
        # worth reading which lines it already holds, and under which dispute.
        if _unresolved_lines(candidates, state):
            known = (
                _disputed_lines(
                    await self._order_disputes(
                        order_summary.order_id,
                        order_created_at,
                        read_options,
                        state.request_ids,
                    ),
                    order_lines,
                    ticket_id,
                )
                if order_summary.order_id is not None
                else {}
            )
            for line in _unresolved_lines(candidates, state):
                held = known.get(line)
                if held is None:
                    continue
                state.line_dispute[line] = held.dispute["id"]
                if held.own:
                    state.line_status[line] = (
                        DatamollDisputeForwardResult.LINE_FORWARDED
                    )
                    state.disputes[held.dispute["id"]] = held.dispute
                else:
                    state.line_status[line] = (
                        DatamollDisputeForwardResult.LINE_ALREADY_REFUNDED
                        if held.refunded
                        else DatamollDisputeForwardResult.LINE_ALREADY_DISPUTED
                    )
            for chunk, conflict in conflicts:
                rest = _unresolved_lines(chunk, state)
                if rest:
                    # Nothing learned about this set: split it without sending
                    # it again.
                    await self._forward_dispute_set(
                        order_reference,
                        ticket_id,
                        reason,
                        rest,
                        options,
                        state,
                        conflict if rest == chunk else None,
                    )
            for line in _unresolved_lines(candidates, state):
                state.line_status[line] = (
                    DatamollDisputeForwardResult.LINE_WINDOW_EXPIRED
                    if state.window_expired
                    else DatamollDisputeForwardResult.LINE_NOT_ACCEPTED
                )

        rows = [
            DatamollDisputeForwardLine(
                line=row.line,
                status=row.status
                if row.matched is None
                else state.line_status[row.matched],
                dispute_id=None
                if row.matched is None
                else state.line_dispute.get(row.matched),
            )
            for row in report
        ]

        if state.created:
            outcome = DatamollDisputeForwardResult.OPENED
        elif state.disputes:
            outcome = DatamollDisputeForwardResult.ALREADY_OPEN
        elif state.window_expired:
            outcome = DatamollDisputeForwardResult.WINDOW_EXPIRED
        else:
            outcome = DatamollDisputeForwardResult.NOT_FORWARDED

        return DatamollDisputeForwardResult(
            outcome=outcome,
            disputes=list(state.disputes.values()),
            lines=rows,
            order=order_summary,
            deadline_at=state.deadline_at,
            request_ids=_request_id_list(state.request_ids),
        )

    async def refresh_disputes(
        self,
        dispute_ids: Iterable[int],
        options: RequestOptions | None = None,
        max_pages: int = 20,
    ) -> DatamollDisputeRefreshResult:
        """Current state of disputes the partner tracks, for a cron job.

        Lists disputes newest first and stops once every tracked id is found or
        a whole page is older than the oldest tracked id, so it costs about one
        request per 100 disputes opened since then.
        """
        max_pages = _positive_int(max_pages, "max_pages")
        if isinstance(dispute_ids, str | bytes):
            raise ValueError("dispute_ids must be positive integers.")
        wanted: dict[int, None] = {}
        for dispute_id in dispute_ids:
            if not _is_int(dispute_id) or dispute_id < 1:
                raise ValueError("dispute_ids must be positive integers.")
            wanted[dispute_id] = None
        if not wanted:
            return DatamollDisputeRefreshResult(
                final={}, pending={}, missing=[], unchecked=[], request_ids=[]
            )

        oldest_wanted = min(wanted)
        found: dict[int, Any] = {}
        request_ids: list[str | None] = []
        scan_complete = False
        for page in range(1, max_pages + 1):
            response = await self.list_disputes(
                {"page": page, "size": DISPUTE_PAGE_SIZE}, options
            )
            request_ids.append(response.request_id)
            items = _dispute_list_items(response)

            # Datamoll lists by creation time, so ids of disputes opened in the
            # same second may come out of order: only a page that is entirely
            # older than the oldest tracked id proves it is not further down.
            newest_on_page: int | None = None
            for dispute in items:
                if not isinstance(dispute, Mapping) or not _is_int(dispute.get("id")):
                    continue
                listed_id = dispute["id"]
                newest_on_page = (
                    listed_id
                    if newest_on_page is None
                    else max(newest_on_page, listed_id)
                )
                if listed_id in wanted:
                    found[listed_id] = dispute

            total = _dispute_list_total(response)
            if (
                len(found) == len(wanted)
                or (newest_on_page is not None and newest_on_page < oldest_wanted)
                or len(items) < DISPUTE_PAGE_SIZE
                or (total is not None and page * DISPUTE_PAGE_SIZE >= total)
            ):
                scan_complete = True
                break

        final: dict[int, Any] = {}
        pending: dict[int, Any] = {}
        missing: list[int] = []
        unchecked: list[int] = []
        for dispute_id in wanted:
            if dispute_id not in found:
                (missing if scan_complete else unchecked).append(dispute_id)
            elif is_dispute_final(found[dispute_id]):
                final[dispute_id] = found[dispute_id]
            else:
                pending[dispute_id] = found[dispute_id]

        return DatamollDisputeRefreshResult(
            final=final,
            pending=pending,
            missing=missing,
            unchecked=unchecked,
            request_ids=_request_id_list(request_ids),
        )

    async def wait_for_order(
        self,
        locator: Mapping[str, Any],
        options: WaitForOrderOptions | None = None,
    ) -> OrderResponse:
        """Polls one order until it is final.

        Raises a retryable `wait_timeout` error when the order is still not
        final after `total_timeout` seconds or `max_attempts` lookups; its
        `details` describe the last observation.
        """
        return await self._wait_until_order_ready(
            locator, options or WaitForOrderOptions(), None
        )

    async def poll_catalog(
        self,
        params: ListCatalogParams | None = None,
        options: CatalogPollOptions | None = None,
    ) -> DatamollPollResult:
        options = options or CatalogPollOptions()
        return await self._poll_paginated(params or {}, options, self.list_catalog)

    async def poll_orders(
        self,
        params: ListOrdersParams | None = None,
        options: OrderPollOptions | None = None,
    ) -> DatamollPollResult:
        options = options or OrderPollOptions()
        return await self._poll_paginated(params or {}, options, self.list_orders)

    async def poll_transactions(
        self,
        params: ListTransactionsParams | None = None,
        options: TransactionPollOptions | None = None,
    ) -> DatamollPollResult:
        options = options or TransactionPollOptions()
        return await self._poll_paginated(params or {}, options, self.list_transactions)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, QueryValue] | None = None,
        body: Any = None,
        options: RequestOptions | None = None,
        response_model: Any | None = None,
        binary: bool = False,
    ) -> DatamollApiResponse[Any]:
        options = options or RequestOptions()
        request_id = (
            _optional_non_empty_string(options.request_id, "request_id")
            or _create_request_id()
        )
        timeout = _positive_finite_number(
            options.timeout if options.timeout is not None else self.timeout, "timeout"
        )
        idempotency_key = _optional_non_empty_string(
            options.idempotency_key, "idempotency_key"
        )
        _require_ascii_header_value(request_id, "request_id", "X-Request-ID")
        _require_ascii_header_value(
            idempotency_key, "idempotency_key", "Idempotency-Key"
        )
        url = f"{self.base_url}{path if path.startswith('/') else f'/{path}'}"
        headers = _build_headers(
            provider_key=self.provider_key,
            user_agent=self.user_agent,
            request_id=request_id,
            idempotency_key=idempotency_key,
            has_body=body is not None,
            extra=options.headers,
            accept=", ".join(_evidence.IMAGE_TYPES) + ", application/json"
            if binary
            else "application/json",
        )
        params = _normalize_query_params(query)

        try:
            response = await self._client.request(
                method,
                url,
                params=params,
                json=body,
                headers=headers,
                timeout=timeout,
            )
        except httpx.TimeoutException as error:
            raise DatamollApiError(
                status_code=0,
                code="timeout",
                message=f"Datamoll request timed out after {timeout}s",
                request_id=request_id,
                cause=error,
            ) from error
        except httpx.RequestError as error:
            raise DatamollApiError(
                status_code=0,
                code="network_error",
                message="Datamoll network request failed",
                request_id=request_id,
                cause=error,
            ) from error

        response_request_id = response.headers.get("x-request-id") or request_id
        if binary and response.status_code < 400:
            return _evidence_response(response, response_request_id)

        payload = _read_json(response)

        if response.status_code >= 400 or _is_order_processing_response(
            response.status_code, payload
        ):
            raise _build_api_error(response, response_request_id, payload)

        if response_model is not None and self.validate_responses:
            payload = _validate_response_payload(
                payload,
                response_model,
                status_code=response.status_code,
                request_id=response_request_id,
            )

        return DatamollApiResponse(
            data=payload,
            status_code=response.status_code,
            request_id=response_request_id,
            rate_limit=_read_rate_limit(response.headers),
        )

    async def _final_order_or_wait(
        self,
        locator: Mapping[str, Any],
        options: WaitForOrderOptions,
        response: OrderResponse,
    ) -> OrderResponse:
        """Returns a final order as is; waits out an order still processing."""
        if not isinstance(response.data, Mapping):
            raise _invalid_response_error(
                "Datamoll order response must be a JSON object", response
            )
        if _is_order_ready(response.data):
            return response

        return await self._wait_until_order_ready(locator, options, None, response)

    async def _wait_until_order_ready(
        self,
        locator: Mapping[str, Any],
        options: WaitForOrderOptions,
        processing: DatamollApiError | None,
        not_ready: OrderResponse | None = None,
    ) -> OrderResponse:
        """The one polling loop behind wait_for_order() and order recovery.

        Every pause, including a long Retry-After, is capped by the time left,
        so the whole wait stays within total_timeout plus one lookup.
        """
        _assert_single_order_locator(locator)
        total_timeout = _non_negative_number(options.total_timeout, "total_timeout")
        interval = _non_negative_number(options.interval, "interval")
        max_attempts = (
            math.inf
            if options.max_attempts is None
            else _positive_int(options.max_attempts, "max_attempts")
        )
        sleep = options.sleep or asyncio.sleep
        is_ready = options.is_ready or _is_order_ready
        deadline = time.monotonic() + total_timeout
        last_error = processing
        last_response = not_ready
        if processing is not None:
            next_delay = get_datamoll_retry_after_seconds(processing, interval)
        else:
            next_delay = interval if not_ready is not None else 0.0
        attempts = 0

        while True:
            await _pause(min(next_delay, max(0.0, deadline - time.monotonic())), sleep)

            attempts += 1
            try:
                response = await self._get_order_by_locator(locator, options)
                if not isinstance(response.data, Mapping):
                    raise _invalid_response_error(
                        "Datamoll order response must be a JSON object", response
                    )
                if is_ready(response.data):
                    return response

                last_response = response
                last_error = None
                next_delay = interval
            except DatamollApiError as error:
                # Manual review is not final, but it will not resolve within a
                # polling window either, so report it at once.
                if _is_order_stalled_error(error) or (
                    not _is_order_not_found_error(error)
                    and not is_retryable_datamoll_error(error)
                ):
                    raise

                last_error = error
                next_delay = get_datamoll_retry_after_seconds(error, interval)

            if attempts >= max_attempts or time.monotonic() >= deadline:
                break

        raise _wait_timeout_error(locator, attempts, last_error, last_response)

    async def _send_dispute_set(
        self,
        order_reference: Mapping[str, Any],
        ticket_id: str,
        reason: str,
        lines: list[str],
        options: RequestOptions | None,
        state: _ForwardState,
    ) -> _Conflict | None:
        """One dispute request for one set of sorted exact order lines.

        Returns None when Datamoll opened the dispute or returned the one it
        already had for this set; otherwise why it refused the set, with how
        many of its lines caused that when Datamoll says so.
        """
        dispute_key = _dispute_lines.dispute_id(ticket_id, lines)
        payload = cast(
            ProviderDisputeCreateRequest,
            {
                **order_reference,
                "external_dispute_id": dispute_key,
                "reason": reason,
                "items": list(lines),
                **({"evidence": state.evidence} if state.evidence else {}),
            },
        )
        try:
            response = await self.create_dispute(
                payload,
                RequestOptions(
                    idempotency_key=dispute_key,
                    timeout=options.timeout if options else None,
                    headers=options.headers if options else None,
                ),
            )
        except DatamollApiError as error:
            state.request_ids.append(error.request_id)
            details = error.details if isinstance(error.details, Mapping) else {}
            if error.code == "dispute_window_expired":
                state.window_expired = True
                if isinstance(details.get("deadline_at"), str):
                    state.deadline_at = details["deadline_at"]
                return _Conflict(error.code, None)
            if error.code in (
                "duplicate_dispute_account",
                "duplicate_pending_dispute",
                "account_already_refunded",
            ):
                count = details.get("count")
                return _Conflict(error.code, count if _is_int(count) else None)
            if error.code == "account_not_found":
                count = details.get("unmatched_count")
                return _Conflict(error.code, count if _is_int(count) else None)
            raise

        state.request_ids.append(response.request_id)
        dispute = response.data
        if not isinstance(dispute, Mapping) or not _is_int(dispute.get("id")):
            raise _invalid_response_error(
                "Datamoll dispute response must contain an id", response
            )
        state.disputes[dispute["id"]] = dispute
        if response.status_code == 201 and dispute.get("reused_existing") is not True:
            state.created = True
        for line in lines:
            state.line_status[line] = DatamollDisputeForwardResult.LINE_FORWARDED
            state.line_dispute[line] = dispute["id"]

        return None

    async def _forward_dispute_set(
        self,
        order_reference: Mapping[str, Any],
        ticket_id: str,
        reason: str,
        lines: list[str],
        options: RequestOptions | None,
        state: _ForwardState,
        known_conflict: _Conflict | None = None,
    ) -> None:
        """Sends a set of lines Datamoll may partly refuse.

        A refusal only says how many lines caused it, so the set is split in
        halves until they are isolated and the other lines still reach
        Datamoll. The split is deterministic, which keeps repeated forwards
        idempotent. `known_conflict` is the refusal this exact set already got,
        so it is not sent again.
        """
        if state.window_expired:
            conflict: _Conflict | None = _Conflict("dispute_window_expired", None)
        elif known_conflict is not None:
            conflict = known_conflict
        else:
            conflict = await self._send_dispute_set(
                order_reference, ticket_id, reason, lines, options, state
            )
        if conflict is None:
            return

        line_status = _CONFLICT_LINE_STATUS[conflict.code]
        if (
            len(lines) == 1
            or conflict.code == "dispute_window_expired"
            or conflict.count == len(lines)
        ):
            for line in lines:
                state.line_status[line] = line_status
            return

        half = (len(lines) + 1) // 2
        await self._forward_dispute_set(
            order_reference, ticket_id, reason, lines[:half], options, state
        )
        await self._forward_dispute_set(
            order_reference, ticket_id, reason, lines[half:], options, state
        )

    async def _order_disputes(
        self,
        order_id: int,
        order_created_at: int | None,
        options: RequestOptions,
        request_ids: list[str | None],
    ) -> list[Mapping[str, Any]]:
        """The partner's Datamoll disputes on one order.

        A dispute can only follow its order, so the list (newest first) is read
        back to the order's creation, at most DISPUTE_LIST_MAX_PAGES pages.
        """
        found: list[Mapping[str, Any]] = []
        for page in range(1, DISPUTE_LIST_MAX_PAGES + 1):
            response = await self.list_disputes(
                {"page": page, "size": DISPUTE_PAGE_SIZE}, options
            )
            request_ids.append(response.request_id)
            items = _dispute_list_items(response)

            reaches_order = False
            for dispute in items:
                if not isinstance(dispute, Mapping):
                    continue
                dispute_order_id = dispute.get("order_id")
                if _is_int(dispute_order_id) and dispute_order_id == order_id:
                    found.append(dispute)
                created_at = _utc_timestamp(dispute.get("created_at"))
                # Timestamps are whole seconds: allow for rounding.
                if (
                    order_created_at is None
                    or created_at is None
                    or created_at >= order_created_at - 2
                ):
                    reaches_order = True

            total = _dispute_list_total(response)
            if (
                not reaches_order
                or len(items) < DISPUTE_PAGE_SIZE
                or (total is not None and page * DISPUTE_PAGE_SIZE >= total)
            ):
                break

        return found

    async def _get_order_by_locator(
        self, locator: Mapping[str, Any], options: RequestOptions
    ) -> OrderResponse:
        request_options = _base_request_options(options)

        if locator.get("order_id") is not None:
            return await self.get_order(int(locator["order_id"]), request_options)

        if locator.get("external_order_id") is not None:
            return await self.get_order_by_external_id(
                str(locator["external_order_id"]), request_options
            )

        return await self.get_order_by_idempotency(
            str(locator["idempotency_key"]), request_options
        )

    async def _poll_paginated(
        self,
        params: Mapping[str, QueryValue],
        options: CatalogPollOptions | OrderPollOptions | TransactionPollOptions,
        list_page: Callable[
            [Any, RequestOptions | None], Awaitable[DatamollApiResponse[TPage]]
        ],
    ) -> DatamollPollResult:
        max_cycles = _positive_int(options.max_cycles, "max_cycles")
        max_pages_per_cycle = _positive_int(
            options.max_pages_per_cycle or DEFAULT_MAX_PAGES_PER_CYCLE,
            "max_pages_per_cycle",
        )
        interval = _non_negative_number(options.interval, "interval")
        max_rate_limit_retries = _non_negative_int(
            options.max_rate_limit_retries, "max_rate_limit_retries"
        )
        max_rate_limit_sleep = _non_negative_number(
            options.max_rate_limit_sleep, "max_rate_limit_sleep"
        )
        rate_limit_min_remaining = _non_negative_int(
            options.rate_limit_min_remaining, "rate_limit_min_remaining"
        )
        sleep = options.sleep or asyncio.sleep
        result = DatamollPollResult(started_at=_utc_now_iso())

        for cycle in range(max_cycles):
            query: dict[str, QueryValue] = dict(params)
            reached_end = False

            for _ in range(max_pages_per_cycle):
                while True:
                    try:
                        page = await list_page(query, _base_request_options(options))
                        break
                    except DatamollApiError as error:
                        if (
                            not _should_retry_rate_limit(
                                error, options.respect_rate_limit
                            )
                            or result.rate_limit_retries >= max_rate_limit_retries
                        ):
                            raise

                        delay = get_datamoll_retry_after_seconds(
                            error, DEFAULT_RATE_LIMIT_RETRY_DELAY
                        )
                        if delay > max_rate_limit_sleep:
                            raise

                        result.rate_limit_retries += 1
                        await _wait_for_poll_rate_limit(
                            result=result,
                            reason="retry-after",
                            delay=delay,
                            attempt=result.rate_limit_retries,
                            request_id=error.request_id,
                            rate_limit=None,
                            error=error,
                            on_rate_limit=options.on_rate_limit,
                            sleep=sleep,
                        )

                page_data = page.data
                if not isinstance(page_data, Mapping):
                    raise _invalid_response_error(
                        "Datamoll paginated response must be a JSON object",
                        page,
                    )

                result.pages += 1
                result.last_request_id = page.request_id
                await _maybe_await(options.on_page(page) if options.on_page else None)

                items = page_data.get("items", [])
                if items is None:
                    items = []
                if not isinstance(items, list):
                    raise _invalid_response_error(
                        "Datamoll paginated response items must be a list",
                        page,
                    )

                for item in items:
                    result.items += 1
                    await _maybe_await(
                        options.on_item(item, page) if options.on_item else None
                    )

                raw_has_more = page_data.get("has_more")
                if raw_has_more not in (None, True, False):
                    raise _invalid_response_error(
                        "Datamoll paginated response has_more must be a boolean",
                        page,
                    )

                has_more = raw_has_more is True
                next_after_id = _normalize_nullable_int(page_data.get("next_after_id"))
                result.next_after_id = next_after_id

                if has_more and next_after_id is None:
                    raise _invalid_response_error(
                        "Datamoll paginated response has_more=true requires next_after_id",
                        page,
                    )

                await _maybe_await(
                    options.on_checkpoint(result, page)
                    if options.on_checkpoint
                    else None
                )

                if not has_more:
                    reached_end = True
                    break

                query = {**query, "after_id": next_after_id}

                if options.respect_rate_limit:
                    delay = _rate_limit_reset_delay(
                        page.rate_limit, rate_limit_min_remaining
                    )
                    if delay is not None:
                        if delay > max_rate_limit_sleep:
                            raise DatamollApiError(
                                status_code=0,
                                code="rate_limit_sleep_exceeded",
                                message=(
                                    "Datamoll polling rate-limit reset delay "
                                    f"{delay}s exceeds max_rate_limit_sleep"
                                ),
                                request_id=page.request_id,
                            )

                        await _wait_for_poll_rate_limit(
                            result=result,
                            reason="reset",
                            delay=delay,
                            attempt=result.rate_limit_sleeps + 1,
                            request_id=page.request_id,
                            rate_limit=page.rate_limit,
                            error=None,
                            on_rate_limit=options.on_rate_limit,
                            sleep=sleep,
                        )

            if not reached_end:
                raise DatamollApiError(
                    status_code=0,
                    code="pagination_limit_exceeded",
                    message=f"Datamoll polling exceeded {max_pages_per_cycle} pages in one cycle",
                    request_id=result.last_request_id,
                )

            result.cycles += 1

            if cycle + 1 < max_cycles:
                await sleep(interval)

        result.stopped_reason = "completed"
        result.finished_at = _utc_now_iso()
        return result

    def _validate_request_payload(self, payload: Any, model: Any) -> Any:
        if not self.validate_requests:
            return payload

        return _validate_request_payload(payload, model)


def _normalize_base_url(base_url: str, allow_insecure_http: bool) -> str:
    if not isinstance(base_url, str) or not base_url.strip():
        raise ValueError("Datamoll Provider API base_url must be a non-empty URL.")

    base_url = base_url.strip()
    parsed = urlparse(base_url)

    if not parsed.scheme or not parsed.hostname:
        raise ValueError(
            "Datamoll Provider API base_url must include a scheme and host."
        )

    if parsed.query or parsed.fragment:
        raise ValueError(
            "Datamoll Provider API base_url must not include query strings or fragments."
        )

    if parsed.scheme != "https" and not (
        allow_insecure_http
        and parsed.scheme == "http"
        and _is_localhost(parsed.hostname)
    ):
        raise ValueError(
            "Datamoll Provider API base_url must use HTTPS. Set allow_insecure_http only for localhost development."
        )

    return base_url.rstrip("/")


def _validate_request_payload(payload: Any, model: Any) -> Any:
    try:
        return _type_adapter(model).validate_python(payload, strict=True)
    except ValidationError as error:
        raise ValueError(
            f"Invalid Datamoll request payload for {_model_name(model)}: {_format_validation_error(error)}"
        ) from error


def _validate_order_payload(payload: Any) -> None:
    if not isinstance(payload, Mapping):
        raise ValueError(
            "Invalid Datamoll order payload: payload must be a JSON object."
        )

    _positive_int(payload.get("product_id"), "product_id")
    _positive_int(payload.get("quantity"), "quantity")
    external_order_id = payload.get("external_order_id")
    _validate_optional_string(external_order_id, "external_order_id", 255)
    # Datamoll trims the stored id, so a padded id would never be found again
    # by the value the caller keeps.
    if (
        isinstance(external_order_id, str)
        and external_order_id.strip() != external_order_id
    ):
        raise ValueError(
            "Invalid Datamoll order payload: external_order_id must not start or end with whitespace."
        )


def _check_dispute_evidence(value: Any) -> None:
    try:
        _evidence.check_evidence(value)
    except ValueError as error:
        raise ValueError(f"Invalid Datamoll dispute payload: {error}") from None


def _validate_dispute_payload(payload: Any) -> None:
    if not isinstance(payload, Mapping):
        raise ValueError(
            "Invalid Datamoll dispute payload: payload must be a JSON object."
        )

    # Datamoll trims the reason with str.strip() and answers 422 when nothing
    # is left, so a reason of Unicode spaces is refused here; its limits are
    # counted in characters, before trimming.
    reason = payload.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("reason must be a non-empty string.")
    if not _is_utf8_text(reason) or len(reason) > DISPUTE_REASON_MAX_CHARACTERS:
        raise ValueError(
            "Invalid Datamoll dispute payload: reason must be UTF-8 text of at most 5000 characters."
        )

    for name in ("external_order_id", "external_dispute_id"):
        value = payload.get(name)
        if value is None:
            continue
        _require_non_empty_string(value, name)
        if not _is_utf8_text(value) or len(value) > 255:
            raise ValueError(
                f"Invalid Datamoll dispute payload: {name} must be UTF-8 text of at most 255 characters."
            )

    order_id = payload.get("order_id")
    if order_id is not None:
        _positive_int(order_id, "order_id")

    # Datamoll prefers order_id and ignores a different external_order_id.
    if (order_id is not None) == (payload.get("external_order_id") is not None):
        raise ValueError(
            "Invalid Datamoll dispute payload: provide exactly one of order_id or external_order_id."
        )

    _check_dispute_evidence(payload.get("evidence"))

    items = payload.get("items")
    if items is None:
        return

    if not isinstance(items, list) or len(items) > DISPUTE_MAX_ITEMS:
        raise ValueError(
            "Invalid Datamoll dispute payload: items must be a list with at most 1000 entries."
        )
    # Datamoll drops blank items, and an empty list disputes the whole order.
    if not items:
        raise ValueError(
            "Invalid Datamoll dispute payload: items must contain at least one line; omit items to dispute the whole order."
        )

    seen: set[str] = set()
    for item in items:
        if (
            not isinstance(item, str)
            or not item.strip()
            or not _is_utf8_text(item)
            or _byte_length(item) > DISPUTE_LINE_MAX_BYTES
        ):
            raise ValueError(
                "Invalid Datamoll dispute payload: each item must be a non-empty string up to 65536 bytes."
            )
        # A repeated line makes Datamoll reject the whole request.
        if item in seen:
            raise ValueError(
                "Invalid Datamoll dispute payload: items must not repeat a line."
            )
        seen.add(item)


def _validate_optional_string(value: object, name: str, max_bytes: int) -> None:
    if value is None:
        return

    normalized = _require_non_empty_string(value, name)
    if _byte_length(normalized) > max_bytes:
        raise ValueError(
            f"Invalid Datamoll request payload: {name} must be at most {max_bytes} bytes."
        )


def _validate_response_payload(
    payload: Any,
    model: Any,
    *,
    status_code: int,
    request_id: str | None,
) -> Any:
    try:
        return _type_adapter(model).validate_python(payload)
    except ValidationError as error:
        raise DatamollApiError(
            status_code=status_code,
            code="invalid_response",
            message=f"Datamoll API response did not match {_model_name(model)}",
            request_id=request_id,
            details=error.errors(include_url=False, include_input=False),
        ) from error


def _type_adapter(model: Any) -> TypeAdapter:
    adapter = _TYPE_ADAPTERS.get(model)
    if adapter is None:
        adapter = TypeAdapter(model)
        _TYPE_ADAPTERS[model] = adapter
    return adapter


def _model_name(model: Any) -> str:
    return getattr(model, "__name__", str(model))


def _format_validation_error(error: ValidationError) -> str:
    first = error.errors(include_url=False, include_input=False)[0]
    location = ".".join(str(part) for part in first.get("loc", ())) or "payload"
    message = first.get("msg", "invalid value")
    return f"{location}: {message}"


def _is_localhost(hostname: str | None) -> bool:
    return hostname in {"localhost", "127.0.0.1", "::1"}


def _resolve_provider_key(
    *, api_key: str | None, api_secret: str | None, provider_key: str | None
) -> str:
    if provider_key is not None:
        return _require_non_empty_string(provider_key, "provider_key")

    if api_key is not None or api_secret is not None:
        return f"{_require_non_empty_string(api_key, 'api_key')}:{_require_non_empty_string(api_secret, 'api_secret')}"

    raise ValueError("Provide either provider_key or both api_key and api_secret.")


def _normalize_language(language: object) -> DatamollLanguage | None:
    if language is None:
        return None

    if not isinstance(language, str) or language not in LANGUAGES:
        raise ValueError("default_language must be one of ru, en, vi, zh.")

    return language  # type: ignore[return-value]


def _with_default_language(
    params: Mapping[str, QueryValue] | None,
    default_language: DatamollLanguage | None,
) -> dict[str, QueryValue]:
    result = dict(params or {})

    if not result.get("language") and default_language:
        result["language"] = default_language

    return result


def _normalize_query_params(
    query: Mapping[str, QueryValue] | None,
) -> dict[str, QueryValue]:
    params: dict[str, QueryValue] = {}

    for key, value in dict(query or {}).items():
        if value is None:
            continue
        if not isinstance(key, str) or key == "":
            raise ValueError(
                "Datamoll query parameter names must be non-empty strings."
            )
        if not isinstance(value, str | int | float | bool):
            raise ValueError(f"Datamoll query parameter {key} must be a scalar value.")
        params[key] = value

    return params


def _build_headers(
    *,
    provider_key: str,
    user_agent: str,
    request_id: str,
    idempotency_key: str | None,
    has_body: bool,
    extra: Mapping[str, str] | None,
    accept: str = "application/json",
) -> dict[str, str]:
    headers: dict[str, str] = {}

    for name, value in (extra or {}).items():
        if not isinstance(name, str) or not isinstance(value, str):
            raise ValueError("Datamoll extra headers must be string key/value pairs.")
        if name.lower() in PROTECTED_HEADERS:
            continue
        _validate_header(name, value)
        headers[name] = value

    headers.update(
        {
            "Accept": accept,
            "X-Provider-Key": provider_key,
            "X-Request-ID": request_id,
            "User-Agent": user_agent,
        }
    )

    if has_body:
        headers["Content-Type"] = "application/json"

    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key

    return headers


def _validate_header(name: str, value: str) -> None:
    if not _HEADER_NAME_RE.fullmatch(name):
        raise ValueError(f"Invalid HTTP header name: {name}")

    if "\r" in value or "\n" in value:
        raise ValueError(f"Invalid HTTP header value for {name}")

    if not value.isascii():
        raise ValueError(
            f"Invalid HTTP header value for {name}: HTTP header values must be ASCII."
        )

    if not _HEADER_VALUE_RE.fullmatch(value):
        raise ValueError(
            f"Invalid HTTP header value for {name}: HTTP header values must be "
            "ASCII without control characters or leading/trailing spaces."
        )


def _require_ascii_header_value(value: str | None, field: str, header: str) -> None:
    """Rejects a value httpx could not send as a header, naming where it came from."""
    if isinstance(value, str) and not value.isascii():
        raise ValueError(
            f"{field} must be ASCII: it is sent as the {header} HTTP header, and "
            "HTTP header values must be ASCII."
        )
    # The SDK strips these values before sending, so only the rest counts.
    if isinstance(value, str) and not _HEADER_VALUE_RE.fullmatch(value.strip()):
        raise ValueError(
            f"{field} must be ASCII without control characters: it is sent as the "
            f"{header} HTTP header, and HTTP header values must be ASCII without them."
        )


def _evidence_response(
    response: httpx.Response, request_id: str | None
) -> DatamollApiResponse[DatamollDisputeEvidenceFile]:
    """A screenshot download, accepted only as one of the three picture types."""
    declared = response.headers.get("content-type", "").split(";")[0].strip().lower()
    content = response.content
    if (
        declared not in _evidence.IMAGE_TYPES
        or _evidence.image_type(content) != declared
    ):
        raise DatamollApiError(
            status_code=response.status_code,
            code="invalid_response",
            message="Datamoll screenshot response must be a PNG, JPEG or WebP picture",
            request_id=request_id,
        )

    return DatamollApiResponse(
        data=DatamollDisputeEvidenceFile(content_type=declared, content=content),
        status_code=response.status_code,
        request_id=request_id,
        rate_limit=_read_rate_limit(response.headers),
    )


def _read_json(response: httpx.Response) -> Any:
    if not response.content:
        return None

    try:
        return response.json()
    except json.JSONDecodeError:
        return response.text


def _build_api_error(
    response: httpx.Response, request_id: str | None, payload: Any
) -> DatamollApiError:
    envelope = (
        payload.get("error")
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict)
        else {}
    )
    code = (
        envelope.get("code")
        if isinstance(envelope.get("code"), str)
        else f"http_{response.status_code}"
    )
    message = (
        envelope.get("message")
        if isinstance(envelope.get("message"), str)
        else f"Datamoll API request failed with status {response.status_code}"
    )

    return DatamollApiError(
        status_code=response.status_code,
        code=code,
        message=message,
        request_id=request_id,
        retry_after=response.headers.get("retry-after"),
        response_body=payload,
        details=envelope.get("details"),
    )


def _read_rate_limit(headers: httpx.Headers) -> DatamollRateLimitInfo:
    return DatamollRateLimitInfo(
        limit=headers.get("ratelimit-limit"),
        remaining=headers.get("ratelimit-remaining"),
        reset=headers.get("ratelimit-reset"),
        retry_after=headers.get("retry-after"),
    )


def _create_request_id() -> str:
    return f"dm-{uuid.uuid4()}"


def _require_non_empty_string(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string.")
    return value.strip()


def _byte_length(value: str) -> int:
    return len(value.encode("utf-8"))


def _optional_non_empty_string(value: object, name: str) -> str | None:
    if value is None:
        return None

    return _require_non_empty_string(value, name)


def _positive_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer.")
    return value


def _non_negative_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer.")
    return value


def _non_negative_number(value: object, name: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or not math.isfinite(float(value))
        or value < 0
    ):
        raise ValueError(f"{name} must be a non-negative number.")
    return float(value)


def _positive_finite_number(value: object, name: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or not math.isfinite(float(value))
        or value <= 0
    ):
        raise ValueError(f"{name} must be a positive finite number.")
    return float(value)


def _replace_idempotency_key(
    options: RequestOptions | None, idempotency_key: str | None
) -> RequestOptions:
    options = options or RequestOptions()
    return RequestOptions(
        idempotency_key=idempotency_key,
        request_id=options.request_id,
        timeout=options.timeout,
        headers=options.headers,
    )


def _base_request_options(
    options: RequestOptions, *, idempotency_key: str | None = None
) -> RequestOptions:
    return RequestOptions(
        idempotency_key=idempotency_key
        if idempotency_key is not None
        else options.idempotency_key,
        request_id=options.request_id,
        timeout=options.timeout,
        headers=options.headers,
    )


def _retry_delay_seconds(error: BaseException | None, fallback: float) -> float:
    if error is None:
        return fallback

    return get_datamoll_retry_after_seconds(error, fallback)


def _should_retry_rate_limit(error: DatamollApiError, respect_rate_limit: bool) -> bool:
    return respect_rate_limit and (
        error.status_code == 429 or error.code == "rate_limited"
    )


def _rate_limit_reset_delay(
    rate_limit: DatamollRateLimitInfo, min_remaining: int
) -> float | None:
    remaining = _parse_non_negative_header_number(rate_limit.remaining)
    if remaining is None or remaining > min_remaining:
        return None

    reset = _parse_non_negative_header_number(rate_limit.reset)
    if reset is None:
        return None

    return reset


def _parse_non_negative_header_number(value: str | None) -> float | None:
    if value is None or value.strip() == "":
        return None

    try:
        parsed = float(value)
    except ValueError:
        return None

    if not math.isfinite(parsed) or parsed < 0:
        return None

    return parsed


async def _wait_for_poll_rate_limit(
    *,
    result: DatamollPollResult,
    reason: str,
    delay: float,
    attempt: int,
    request_id: str | None,
    rate_limit: DatamollRateLimitInfo | None,
    error: BaseException | None,
    on_rate_limit: Callable[[DatamollRateLimitEvent], MaybeAwaitable] | None,
    sleep: Callable[[float], Awaitable[None]],
) -> None:
    await _maybe_await(
        on_rate_limit(
            DatamollRateLimitEvent(
                reason=reason,  # type: ignore[arg-type]
                delay=delay,
                attempt=attempt,
                request_id=request_id,
                rate_limit=rate_limit,
                error=error,
            )
        )
        if on_rate_limit
        else None
    )

    if delay <= 0:
        return

    result.rate_limit_sleeps += 1
    result.rate_limit_sleep += delay
    await sleep(delay)


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _is_order_not_found_error(error: DatamollApiError) -> bool:
    return error.status_code == 404 or error.code == "order_not_found"


def _is_order_processing_error(error: DatamollApiError) -> bool:
    return error.code in ("order_processing", "order_processing_pending")


def _is_order_stalled_error(error: DatamollApiError) -> bool:
    """Not final, but needs a person: it may complete or fail hours later."""
    return error.code in ("order_manual_review", "order_result_unavailable")


def _is_rate_limited_error(error: BaseException | None) -> bool:
    return isinstance(error, DatamollApiError) and error.status_code == 429


def _is_order_processing_response(status_code: int, payload: Any) -> bool:
    return (
        status_code == 202
        and isinstance(payload, dict)
        and isinstance(payload.get("error"), dict)
        and payload["error"].get("code") == "order_processing"
    )


def _assert_external_order_id_addressable(external_order_id: str) -> None:
    # Order lookup takes the id as one path segment, and Datamoll decodes %2F
    # before routing, so an id with "/" can be created but never found again.
    if "/" in external_order_id:
        raise ValueError(
            'external_order_id must not contain "/": Datamoll cannot look such an order up, so a timeout could not be recovered. Use another separator.'
        )


def _require_delivered(response: OrderResponse) -> OrderResponse:
    """create_order_with_recovery() returns only goods that can be handed over."""
    order = dict(response.data) if isinstance(response.data, Mapping) else {}
    status = order.get("status") if isinstance(order.get("status"), str) else None
    payment_status = (
        order.get("payment_status")
        if isinstance(order.get("payment_status"), str)
        else None
    )
    if status == "fulfilled" and payment_status in (None, "paid"):
        return response

    order.pop("items", None)
    raise DatamollApiError(
        status_code=response.status_code,
        code="order_not_delivered",
        message=(
            f"Datamoll order is {'unknown' if status is None else status}/"
            f"{'unknown' if payment_status is None else payment_status} and has "
            "nothing to deliver. Do not hand it over; contact Datamoll support "
            "with the request id if this is unexpected."
        ),
        request_id=response.request_id,
        response_body=order,
        details={
            "order_id": order.get("order_id"),
            "status": status,
            "payment_status": payment_status,
        },
    )


def _wait_timeout_error(
    locator: Mapping[str, Any],
    attempts: int,
    last_error: DatamollApiError | None,
    last_response: OrderResponse | None,
) -> DatamollApiError:
    order_status = None
    if (
        last_error is None
        and last_response is not None
        and isinstance(last_response.data, Mapping)
    ):
        status = last_response.data.get("status")
        order_status = status if isinstance(status, str) else None
    progress = (
        last_error.details
        if last_error is not None and isinstance(last_error.details, Mapping)
        else {}
    )

    if last_error is not None:
        last_status_code: int | None = last_error.status_code
        request_id = last_error.request_id
    elif last_response is not None:
        last_status_code = last_response.status_code
        request_id = last_response.request_id
    else:
        last_status_code = None
        request_id = None

    return DatamollApiError(
        status_code=0,
        code="wait_timeout",
        message=(
            "Datamoll order is not final yet; it may still complete. Keep the "
            "local order pending and check it again later with the same "
            "identifier."
        ),
        request_id=request_id,
        retry_after=last_error.retry_after if last_error is not None else None,
        details={
            "locator": dict(locator),
            "attempts": attempts,
            "last_status_code": last_status_code,
            "last_error_code": last_error.code if last_error is not None else None,
            "last_order_status": order_status,
            "requested_quantity": progress.get("requested_quantity"),
            "delivered_quantity": progress.get("delivered_quantity"),
        },
        cause=last_error,
    )


async def _pause(seconds: float, sleep: Callable[[float], Awaitable[None]]) -> None:
    if seconds > 0:
        await sleep(seconds)


@dataclass(frozen=True)
class _Conflict:
    """Why Datamoll refused a set of lines, and how many lines caused it."""

    code: str
    count: int | None


class _HeldLine(NamedTuple):
    dispute: Mapping[str, Any]
    own: bool
    refunded: bool


@dataclass
class _ForwardState:
    window_expired: bool
    deadline_at: str | None
    request_ids: list[str | None]
    disputes: dict[int, Any] = field(default_factory=dict)
    created: bool = False
    line_status: dict[str, str] = field(default_factory=dict)
    line_dispute: dict[str, int] = field(default_factory=dict)
    evidence: list[Any] | None = None


_CONFLICT_LINE_STATUS = {
    "dispute_window_expired": DatamollDisputeForwardResult.LINE_WINDOW_EXPIRED,
    "duplicate_dispute_account": DatamollDisputeForwardResult.LINE_ALREADY_DISPUTED,
    "duplicate_pending_dispute": DatamollDisputeForwardResult.LINE_ALREADY_DISPUTED,
    "account_already_refunded": DatamollDisputeForwardResult.LINE_ALREADY_REFUNDED,
    "account_not_found": DatamollDisputeForwardResult.LINE_NOT_ACCEPTED,
}


def _dispute_ticket_id(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("ticket_id must be a non-empty string.")
    if not _TICKET_ID_RE.fullmatch(value) or len(value) > DISPUTE_TICKET_MAX_BYTES:
        raise ValueError(
            "ticket_id must be at most 200 visible ASCII characters without leading or trailing spaces."
        )
    return value


def _dispute_reason(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("reason must be a non-empty string.")
    if not _is_utf8_text(value):
        raise ValueError("reason must be valid UTF-8 text.")
    # str.strip() trims the same Unicode whitespace Datamoll trims.
    reason = value.strip()
    if len(reason) > DISPUTE_REASON_MAX_CHARACTERS:
        reason = reason[:DISPUTE_REASON_MAX_CHARACTERS].rstrip()
    return reason


def _dispute_order_reference(request: Mapping[str, Any]) -> dict[str, Any]:
    external_order_id = request.get("external_order_id")
    if isinstance(external_order_id, str):
        # Datamoll trims the ids it stores and looks up, so a padded copy of the
        # id names the same order and a blank one names none (Datamoll then
        # uses order_id, as here); the trimmed id is what gets sent.
        external_order_id = external_order_id.strip()
    order_id = request.get("order_id")
    has_external = external_order_id is not None and external_order_id != ""
    if has_external == (order_id is not None):
        raise ValueError("Provide exactly one of external_order_id or order_id.")
    if order_id is not None:
        if not _is_int(order_id) or order_id < 1:
            raise ValueError("order_id must be a positive integer.")
        return {"order_id": order_id}

    if not isinstance(external_order_id, str):
        raise ValueError("external_order_id must be a non-empty string.")
    _assert_external_order_id_addressable(external_order_id)
    if len(external_order_id) > 255:
        raise ValueError("external_order_id must be at most 255 characters.")
    return {"external_order_id": external_order_id}


def _forward_dispute_lines(request: Mapping[str, Any]) -> list[str] | None:
    """The disputed lines, blank ones dropped; None disputes the whole order."""
    lines = request.get("lines")
    if lines is None:
        return None
    if not isinstance(lines, list | tuple) or len(lines) > FORWARD_MAX_LINES:
        raise ValueError(
            "lines must be a list with at most 10000 entries, or None for the whole order."
        )

    clean: list[str] = []
    for line in lines:
        if not isinstance(line, str):
            raise ValueError("Each dispute line must be a string.")
        if line.strip():
            clean.append(line)
    # An empty list would make Datamoll dispute the whole order.
    if not clean:
        raise ValueError(
            "lines must contain at least one non-empty line; pass None to dispute the whole order."
        )
    return clean


def _forward_result(
    outcome: str,
    lines: Sequence[str],
    order: DatamollDisputeOrder | None,
    request_ids: list[str | None],
) -> DatamollDisputeForwardResult:
    """A result for an order that could not be disputed: nothing was sent."""
    return DatamollDisputeForwardResult(
        outcome=outcome,
        disputes=[],
        lines=[
            DatamollDisputeForwardLine(
                line=line,
                status=DatamollDisputeForwardResult.LINE_NOT_IN_ORDER,
                dispute_id=None,
            )
            for line in lines
        ],
        order=order,
        deadline_at=None,
        request_ids=_request_id_list(request_ids),
    )


def _disputed_lines(
    disputes: list[Mapping[str, Any]], order_lines: list[str], ticket_id: str
) -> dict[str, _HeldLine]:
    """Order lines that already sit in one of these disputes.

    Found through the `submitted_preview` Datamoll keeps for each item. An item
    counts only when it points to exactly one order line; a dispute of this
    ticket wins over another one.
    """
    line_index = _dispute_lines.index(order_lines)
    own_id = re.compile(re.escape(ticket_id) + r":[0-9a-f]{16}")
    held: dict[str, _HeldLine] = {}
    for dispute in disputes:
        items = dispute.get("items")
        if not _is_int(dispute.get("id")) or not isinstance(items, list):
            continue
        external_id = dispute.get("external_dispute_id")
        own = isinstance(external_id, str) and own_id.fullmatch(external_id) is not None
        for item in items:
            if not isinstance(item, Mapping) or not isinstance(
                item.get("submitted_preview"), str
            ):
                continue
            lines = _dispute_lines.lines_for_preview(
                item["submitted_preview"], line_index
            )
            if len(lines) != 1:
                continue
            earlier = held.get(lines[0])
            if earlier is not None and (earlier.own or not own):
                continue
            held[lines[0]] = _HeldLine(
                dispute=dispute, own=own, refunded=item.get("status") == "refunded"
            )

    return held


def _unresolved_lines(lines: list[str], state: _ForwardState) -> list[str]:
    """Lines that have no outcome yet."""
    return [line for line in lines if line not in state.line_status]


def _dispute_chunks(lines: list[str]) -> list[list[str]]:
    """Splits sorted lines into request-sized sets.

    At most DISPUTE_MAX_ITEMS lines and DISPUTE_MAX_ITEM_BYTES of encoded JSON
    each, counted with the measure every Datamoll SDK uses, so the sets (and
    the dispute ids derived from them) are the same in all of them.
    """
    chunks: list[list[str]] = []
    chunk: list[str] = []
    size = 0
    for line in lines:
        line_size = _dispute_lines.request_cost(line)
        if chunk and (
            len(chunk) >= DISPUTE_MAX_ITEMS or size + line_size > DISPUTE_MAX_ITEM_BYTES
        ):
            chunks.append(chunk)
            chunk = []
            size = 0
        chunk.append(line)
        size += line_size
    if chunk:
        chunks.append(chunk)

    return chunks


def _dispute_list_items(response: DatamollApiResponse[Any]) -> list[Any]:
    items = response.data.get("items") if isinstance(response.data, Mapping) else None
    if not isinstance(items, list):
        raise _invalid_response_error(
            "Datamoll dispute list must contain an items list", response
        )
    return items


def _dispute_list_total(response: DatamollApiResponse[Any]) -> int | None:
    total = response.data.get("total") if isinstance(response.data, Mapping) else None
    return total if _is_int(total) else None


def _utc_timestamp(value: object) -> int | None:
    """Unix time of a Datamoll timestamp.

    Dispute timestamps come without a zone and are UTC, so they are never read
    in the local zone.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return math.floor(parsed.timestamp())


def _utc_text(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _request_id_list(request_ids: Iterable[str | None]) -> list[str]:
    return [request_id for request_id in request_ids if isinstance(request_id, str)]


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_utf8_text(value: str) -> bool:
    """False for text with lone surrogates, which UTF-8 cannot carry."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _assert_single_order_locator(locator: Mapping[str, Any]) -> None:
    values = [
        locator.get("order_id"),
        locator.get("external_order_id"),
        locator.get("idempotency_key"),
    ]
    provided = [value for value in values if value not in (None, "")]

    if len(provided) != 1:
        raise ValueError(
            "Provide exactly one order locator: order_id, external_order_id, or idempotency_key."
        )


def _is_order_ready(order: ProviderOrderResponse) -> bool:
    status = order.get("status")
    if not isinstance(status, str):
        return True

    return status.lower() not in {"created", "pending", "processing", "queued"}


def _normalize_nullable_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None

    if isinstance(value, int):
        return value

    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())

    return None


def _invalid_response_error(
    message: str, response: DatamollApiResponse[Any]
) -> DatamollApiError:
    return DatamollApiError(
        status_code=response.status_code,
        code="invalid_response",
        message=message,
        request_id=response.request_id,
        response_body=response.data,
    )


async def _maybe_await(value: MaybeAwaitable) -> None:
    if inspect.isawaitable(value):
        await value
