from __future__ import annotations

import hashlib
import json
import math
import os
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest
from datamoll_provider import (
    CreateOrderWithRecoveryOptions,
    DatamollApiError,
    DatamollDisputeForwardResult,
    DatamollProviderClient,
    PollOptions,
    RequestOptions,
    WaitForOrderOptions,
    __version__,
    dispute_evidence,
    dispute_id_from_transaction,
    dispute_line_outcomes,
    get_datamoll_request_id,
    get_datamoll_retry_after_seconds,
    is_datamoll_api_error,
    is_dispute_final,
    is_retryable_datamoll_error,
)
from datamoll_provider import _dispute_lines as dispute_lines


def json_response(
    data: object, *, status_code: int = 200, headers: dict[str, str] | None = None
) -> httpx.Response:
    return httpx.Response(
        status_code,
        json=data,
        headers={"content-type": "application/json", **(headers or {})},
    )


def make_client(handler, **kwargs):
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = DatamollProviderClient(
        provider_key="key:secret", http_client=http_client, **kwargs
    )
    return client, http_client


def balance_payload() -> dict[str, object]:
    return {
        "partner_id": 7,
        "balance": "100.00",
        "total_balance": "100.00",
        "held_balance": "0.00",
        "active_holds_count": 0,
        "credit_limit": "0.00",
        "available_balance": "100.00",
        "currency": "USD",
    }


def order_payload(
    *,
    order_id: int = 1,
    external_order_id: str | None = "partner-order-1",
    status: str = "fulfilled",
    items: list[str] | None = None,
) -> dict[str, object]:
    return {
        "order_id": order_id,
        "external_order_id": external_order_id,
        "status": status,
        "payment_status": "paid",
        "product_id": 5,
        "quantity": 1,
        "unit_price": "1.00",
        "total_amount": "1.00",
        "currency": "USD",
        "items": items if items is not None else ["login:password"],
        "created_at": "2026-05-21T00:00:00Z",
        "reused_existing": False,
    }


def order_summary(
    order_id: int, external_order_id: str | None = None
) -> dict[str, object]:
    return {
        "order_id": order_id,
        "external_order_id": external_order_id,
        "status": "fulfilled",
        "payment_status": "paid",
        "product_id": 5,
        "quantity": 1,
        "unit_price": "1.00",
        "total_amount": "1.00",
        "currency": "USD",
        "created_at": "2026-05-21T00:00:00Z",
    }


def order_list_payload(
    *,
    items: list[dict[str, object]] | None = None,
    has_more: bool = False,
    next_after_id: int | str | None = None,
    limit: int = 100,
) -> dict[str, object]:
    return {
        "partner_id": 7,
        "items": items if items is not None else [],
        "limit": limit,
        "has_more": has_more,
        "next_after_id": next_after_id,
        "after_id": None,
        "status": None,
        "product_id": None,
        "external_order_id": None,
        "created_from": None,
        "created_to": None,
    }


def dispute_payload(
    *,
    dispute_id: int = 55,
    external_dispute_id: str | None = "ticket-555",
    status: str = "pending",
) -> dict[str, object]:
    return {
        "id": dispute_id,
        "channel_id": 7,
        "partner_name": "Partner",
        "order_id": 10,
        "external_order_id": "partner-order-1",
        "external_dispute_id": external_dispute_id,
        "product_id": 5,
        "product_name": "Product",
        "status": status,
        "resolution": None,
        "reason": "Invalid credentials",
        "admin_reason": None,
        "requested_count": 1,
        "matched_count": 1,
        "refund_amount": "0.00",
        "created_at": "2026-05-22T00:00:00Z",
        "resolved_at": None,
        "reused_existing": False,
        "items": [
            {
                "id": 100,
                "product_id": 5,
                "status": "pending",
                "resolution": None,
                "partner_refund_amount": "0.00",
                "submitted_preview": "login:***",
                "created_at": "2026-05-22T00:00:00Z",
                "resolved_at": None,
            }
        ],
    }


@pytest.mark.asyncio
async def test_sends_auth_request_id_and_idempotency_headers() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return json_response(
            order_payload(order_id=1),
            status_code=201,
            headers={"x-request-id": "req_test"},
        )

    client, http_client = make_client(
        handler, base_url="https://example.test/api/v1/provider/"
    )
    try:
        result = await client.create_order(
            {"product_id": 5, "quantity": 1, "external_order_id": "partner-order-1"}
        )
    finally:
        await http_client.aclose()

    assert result.request_id == "req_test"
    assert len(calls) == 1
    assert str(calls[0].url) == "https://example.test/api/v1/provider/orders"
    assert calls[0].headers["x-provider-key"] == "key:secret"
    assert calls[0].headers["idempotency-key"] == "partner-order-1"
    assert calls[0].headers["content-type"] == "application/json"


@pytest.mark.asyncio
async def test_rejects_insecure_non_local_base_urls_and_preserves_security_headers() -> (
    None
):
    with pytest.raises(ValueError, match="base_url must use HTTPS"):
        DatamollProviderClient(
            provider_key="key:secret",
            base_url="http://evil.example/api/v1/provider",
            http_client=httpx.AsyncClient(
                transport=httpx.MockTransport(lambda request: json_response({}))
            ),
        )

    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return json_response(balance_payload())

    client, http_client = make_client(
        handler,
        base_url="http://localhost:9000/api/v1/provider",
        allow_insecure_http=True,
    )
    try:
        await client.get_balance(
            RequestOptions(
                request_id="safe-request",
                headers={
                    "X-Provider-Key": "attacker",
                    "X-Request-ID": "attacker-request",
                    "User-Agent": "attacker-agent",
                },
            )
        )
    finally:
        await http_client.aclose()

    assert str(calls[0].url) == "http://localhost:9000/api/v1/provider/balance"
    assert calls[0].headers["x-provider-key"] == "key:secret"
    assert calls[0].headers["x-request-id"] == "safe-request"
    assert (
        calls[0].headers["user-agent"] == f"datamoll-provider-sdk-python/{__version__}"
    )


@pytest.mark.asyncio
async def test_rejects_invalid_constructor_values() -> None:
    http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: json_response({}))
    )
    try:
        with pytest.raises(ValueError, match="provider_key must be a non-empty string"):
            DatamollProviderClient(provider_key="   ", http_client=http_client)

        with pytest.raises(ValueError, match="api_secret must be a non-empty string"):
            DatamollProviderClient(
                api_key="key", api_secret="", http_client=http_client
            )

        with pytest.raises(ValueError, match="base_url must include a scheme and host"):
            DatamollProviderClient(
                provider_key="key:secret",
                base_url="https:///api/v1/provider",
                http_client=http_client,
            )

        with pytest.raises(ValueError, match="base_url must not include query"):
            DatamollProviderClient(
                provider_key="key:secret",
                base_url="https://example.test/api/v1/provider?token=bad",
                http_client=http_client,
            )

        with pytest.raises(
            ValueError, match="timeout must be a positive finite number"
        ):
            DatamollProviderClient(
                provider_key="key:secret", timeout=math.inf, http_client=http_client
            )

        with pytest.raises(ValueError, match="default_language must be one of"):
            DatamollProviderClient(
                provider_key="key:secret",
                default_language="de",  # type: ignore[arg-type]
                http_client=http_client,
            )
    finally:
        # Constructor validation should not transfer ownership of injected clients.
        await http_client.aclose()


@pytest.mark.asyncio
async def test_throws_typed_errors_with_request_id_and_retry_hints() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response(
            {"error": {"code": "rate_limited", "message": "Too many requests"}},
            status_code=429,
            headers={"x-request-id": "req_rate", "retry-after": "30"},
        )

    client, http_client = make_client(handler)
    try:
        with pytest.raises(DatamollApiError) as captured:
            await client.get_balance()
    finally:
        await http_client.aclose()

    error = captured.value
    assert is_datamoll_api_error(error)
    assert is_retryable_datamoll_error(error)
    assert get_datamoll_request_id(error) == "req_rate"
    assert get_datamoll_retry_after_seconds(error) == 30
    assert error.status_code == 429
    assert error.code == "rate_limited"
    assert error.retryable is True


@pytest.mark.asyncio
async def test_validates_successful_response_models_without_leaking_payload() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response(
            {"partner_id": "not-an-int", "balance": "100.00"},
            headers={"x-request-id": "req_invalid_response"},
        )

    client, http_client = make_client(handler)
    try:
        with pytest.raises(DatamollApiError) as captured:
            await client.get_balance()
    finally:
        await http_client.aclose()

    error = captured.value
    assert error.code == "invalid_response"
    assert error.request_id == "req_invalid_response"
    assert error.response_body is None
    assert "ProviderBalanceResponse" in error.message
    assert error.details
    assert "not-an-int" not in json.dumps(error.details)


def product_payload(**extra: object) -> dict[str, object]:
    return {
        "product_id": 5,
        "name": "Facebook USA",
        "price": "10.00",
        "currency": "USD",
        "stock": 12,
        "min_order": 1,
        "max_order": 3,
        "category_id": 2,
        "category_name": "Accounts",
        "description": "Fresh accounts.",
        "country": "us",
        "image_url": None,
        "content_language": "en",
        "available_languages": ["en"],
        "fallback_applied": False,
        "updated_at": "2026-12-08T00:00:00Z",
        **extra,
    }


@pytest.mark.asyncio
async def test_description_product_is_sent_and_its_blocks_survive_validation() -> None:
    calls: list[httpx.Request] = []
    blocks = {
        "faq": None,
        "rules": "Check the accounts within 24 hours.",
        "refund_policy": "An account that does not log in is replaced.",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        product = (
            product_payload(**blocks)
            if request.url.params.get("description") == "product"
            else product_payload()
        )
        if request.url.path.endswith("/catalog"):
            return json_response(
                {
                    "partner_id": 7,
                    "items": [product],
                    "limit": 100,
                    "has_more": False,
                    "next_after_id": None,
                    "only_in_stock": False,
                    "category_id": None,
                    "updated_since": None,
                }
            )
        return json_response(product)

    client, http_client = make_client(handler)
    try:
        catalog = await client.list_catalog({"description": "product"})
        product = await client.get_product(5, {"description": "product"})
        default = await client.get_product(5)
    finally:
        await http_client.aclose()

    assert [request.url.params.get("description") for request in calls] == [
        "product",
        "product",
        None,
    ]
    for item in (catalog.data["items"][0], product.data):
        assert {key: item[key] for key in blocks} == blocks
    assert not set(blocks) & set(default.data)


@pytest.mark.asyncio
async def test_order_archive_fields_survive_request_and_response_validation() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return json_response(
            {**order_payload(), "archive_url": "https://example.test/a.zip"},
            status_code=201,
        )

    client, http_client = make_client(handler)
    try:
        result = await client.create_order(
            {
                "product_id": 5,
                "quantity": 2,
                "external_order_id": "partner-order-1",
                "archive": True,
                "archive_fallback": True,
            }
        )
    finally:
        await http_client.aclose()

    body = json.loads(calls[0].content)
    assert body["archive"] is True
    assert body["archive_fallback"] is True
    assert result.data["archive_url"] == "https://example.test/a.zip"


@pytest.mark.asyncio
async def test_requires_external_order_id_for_safe_order_recovery() -> None:
    client, http_client = make_client(lambda request: json_response({}))
    try:
        with pytest.raises(
            ValueError, match="external_order_id must be a non-empty string"
        ):
            await client.create_order_with_recovery({"product_id": 5, "quantity": 1})
    finally:
        await http_client.aclose()


@pytest.mark.asyncio
async def test_rejects_invalid_request_runtime_options_before_http_calls() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return json_response({})

    client, http_client = make_client(handler)
    try:
        with pytest.raises(
            ValueError, match="idempotency_key must be a non-empty string"
        ):
            await client.create_order(
                {"product_id": 5, "quantity": 1},
                RequestOptions(idempotency_key=" "),
            )

        with pytest.raises(ValueError, match="Invalid Datamoll request payload"):
            await client.create_order(
                {"product_id": 5, "quantity": 1, "external_order_id": 123}
            )

        with pytest.raises(ValueError, match="Invalid Datamoll request payload"):
            await client.create_order({"product_id": "5", "quantity": 1})

        with pytest.raises(ValueError, match="product_id must be a positive integer"):
            await client.create_order({"product_id": 0, "quantity": 1})

        with pytest.raises(ValueError, match="reason must be a non-empty string"):
            await client.create_dispute({"reason": ""})

        with pytest.raises(ValueError, match="dispute_id must be a positive integer"):
            await client.get_dispute(0)

        with pytest.raises(
            ValueError, match="external_order_id must be a non-empty string"
        ):
            await client.get_order_by_external_id(" ")

        with pytest.raises(
            ValueError, match="idempotency_key must be a non-empty string"
        ):
            await client.get_order_by_idempotency(" ")

        with pytest.raises(ValueError, match="Datamoll query parameter status"):
            await client.list_disputes({"status": ["pending"]})  # type: ignore[typeddict-item]

        with pytest.raises(ValueError, match="request_id must be a non-empty string"):
            await client.get_balance(RequestOptions(request_id=" "))

        with pytest.raises(
            ValueError, match="timeout must be a positive finite number"
        ):
            await client.get_balance(RequestOptions(timeout=0))

        with pytest.raises(ValueError, match="Invalid HTTP header value"):
            await client.get_balance(
                RequestOptions(headers={"X-Datamoll-Test": "bad\nvalue"})
            )
    finally:
        await http_client.aclose()

    assert calls == 0


@pytest.mark.asyncio
async def test_recovers_order_by_external_id_after_ambiguous_network_failure() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url}")
        if len(calls) == 1:
            raise httpx.ConnectError("socket closed", request=request)

        return json_response(
            order_payload(
                order_id=10, external_order_id="partner order+1", status="fulfilled"
            ),
            headers={"x-request-id": "req_recovered"},
        )

    client, http_client = make_client(
        handler, base_url="https://example.test/api/v1/provider"
    )
    try:
        order = await client.create_order_with_recovery(
            {"product_id": 5, "quantity": 1, "external_order_id": "partner order+1"}
        )
    finally:
        await http_client.aclose()

    assert order.data["order_id"] == 10
    assert order.data["status"] == "fulfilled"
    assert calls == [
        "POST https://example.test/api/v1/provider/orders",
        "GET https://example.test/api/v1/provider/orders/by-external-id/partner%20order%2B1",
    ]


@pytest.mark.asyncio
async def test_polls_same_external_order_after_http_202_processing() -> None:
    calls: list[httpx.Request] = []
    sleeps: list[float] = []
    responses = [
        json_response(
            {
                "error": {
                    "code": "order_processing",
                    "message": "Order was accepted and is still processing",
                    "details": {
                        "operation_id": 41,
                        "status": "accepted",
                        "external_order_id": "partner-order-202",
                        "retry": "same_idempotency_key",
                    },
                }
            },
            status_code=202,
            headers={"retry-after": "2", "x-request-id": "req_accepted"},
        ),
        json_response(
            {
                "error": {
                    "code": "order_processing",
                    "message": "Order is processing",
                    "details": {"operation_id": 41, "status": "processing"},
                }
            },
            status_code=202,
            headers={"retry-after": "1", "x-request-id": "req_processing"},
        ),
        json_response(
            order_payload(
                order_id=41,
                external_order_id="partner-order-202",
                status="fulfilled",
            ),
            headers={"x-request-id": "req_fulfilled"},
        ),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return responses.pop(0)

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    client, http_client = make_client(
        handler, base_url="https://example.test/api/v1/provider"
    )
    try:
        order = await client.create_order_with_recovery(
            {
                "product_id": 5,
                "quantity": 1,
                "external_order_id": "partner-order-202",
            },
            CreateOrderWithRecoveryOptions(
                processing_interval=0,
                processing_max_attempts=3,
                sleep=sleep,
            ),
        )
    finally:
        await http_client.aclose()

    assert order.status_code == 200
    assert order.request_id == "req_fulfilled"
    assert order.data["order_id"] == 41
    assert [request.method for request in calls] == ["POST", "GET", "GET"]
    assert calls[1].url == calls[2].url
    assert calls[0].headers["idempotency-key"] == "partner-order-202"
    assert sleeps == [2.0, 1.0]


@pytest.mark.asyncio
async def test_raw_create_order_exposes_typed_http_202_processing() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return json_response(
            {"error": {"code": "order_processing", "message": "Accepted"}},
            status_code=202,
            headers={"retry-after": "3", "x-request-id": "req_202"},
        )

    client, http_client = make_client(handler)
    try:
        with pytest.raises(DatamollApiError) as exc_info:
            await client.create_order(
                {
                    "product_id": 5,
                    "quantity": 1,
                    "external_order_id": "partner-order-raw-202",
                }
            )
    finally:
        await http_client.aclose()

    assert exc_info.value.status_code == 202
    assert exc_info.value.code == "order_processing"
    assert exc_info.value.request_id == "req_202"
    assert exc_info.value.retry_after == "3"
    assert exc_info.value.retryable is True


@pytest.mark.asyncio
async def test_retries_original_order_payload_when_recovery_lookup_returns_missing() -> (
    None
):
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            raise httpx.ReadTimeout("timeout", request=request)

        if len(calls) == 2:
            return json_response(
                {"error": {"code": "order_not_found", "message": "Order not found"}},
                status_code=404,
                headers={"x-request-id": "req_missing"},
            )

        return json_response(
            order_payload(
                order_id=11, external_order_id="partner-order-2", status="fulfilled"
            ),
            status_code=201,
            headers={"x-request-id": "req_created"},
        )

    client, http_client = make_client(
        handler, base_url="https://example.test/api/v1/provider"
    )
    try:
        order = await client.create_order_with_recovery(
            {"product_id": 5, "quantity": 1, "external_order_id": "partner-order-2"}
        )
    finally:
        await http_client.aclose()

    assert order.request_id == "req_created"
    assert [call.method for call in calls] == ["POST", "GET", "POST"]
    assert calls[0].content == calls[2].content
    assert calls[2].headers["idempotency-key"] == "partner-order-2"


@pytest.mark.asyncio
async def test_does_not_retry_terminal_business_errors() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url}")
        return json_response(
            {"error": {"code": "idempotency_mismatch", "message": "Payload changed"}},
            status_code=422,
            headers={"x-request-id": "req_bad"},
        )

    client, http_client = make_client(handler)
    try:
        with pytest.raises(DatamollApiError) as captured:
            await client.create_order_with_recovery(
                {"product_id": 5, "quantity": 1, "external_order_id": "partner-order-3"}
            )
    finally:
        await http_client.aclose()

    assert captured.value.code == "idempotency_mismatch"
    assert captured.value.retryable is False
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_waits_for_order_until_it_exists_and_becomes_ready() -> None:
    responses = [
        json_response(
            {"error": {"code": "order_not_found", "message": "Order not found"}},
            status_code=404,
            headers={"x-request-id": "req_missing"},
        ),
        json_response(
            order_payload(
                order_id=12, external_order_id="partner-order-4", status="processing"
            ),
            headers={"x-request-id": "req_processing"},
        ),
        json_response(
            order_payload(
                order_id=12, external_order_id="partner-order-4", status="fulfilled"
            ),
            headers={"x-request-id": "req_done"},
        ),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return responses.pop(0)

    client, http_client = make_client(handler)
    try:
        order = await client.wait_for_order(
            {"external_order_id": "partner-order-4"},
            WaitForOrderOptions(interval=0, max_attempts=3),
        )
    finally:
        await http_client.aclose()

    assert order.request_id == "req_done"
    assert order.data["status"] == "fulfilled"


@pytest.mark.asyncio
async def test_creates_and_reads_disputes_with_idempotency_and_request_correlation() -> (
    None
):
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return json_response(
                dispute_payload(),
                status_code=201,
                headers={"x-request-id": "req_dispute_create"},
            )

        if len(calls) == 2:
            return json_response(
                {"items": [dispute_payload()], "total": 1, "page": 1, "size": 20},
                headers={"x-request-id": "req_dispute_list"},
            )

        return json_response(
            dispute_payload(dispute_id=55),
            headers={"x-request-id": "req_dispute_get"},
        )

    client, http_client = make_client(
        handler, base_url="https://example.test/api/v1/provider"
    )
    try:
        created = await client.create_dispute(
            {
                "external_order_id": "partner-order-1",
                "external_dispute_id": "ticket-555",
                "reason": "Invalid credentials",
                "items": ["login:password"],
            }
        )
        listed = await client.list_disputes(
            {"status": "pending", "page": 1, "size": 20}
        )
        fetched = await client.get_dispute(55)
    finally:
        await http_client.aclose()

    assert created.request_id == "req_dispute_create"
    assert listed.request_id == "req_dispute_list"
    assert fetched.request_id == "req_dispute_get"
    assert str(calls[0].url) == "https://example.test/api/v1/provider/disputes"
    assert calls[0].headers["idempotency-key"] == "ticket-555"
    assert json.loads(calls[0].content) == {
        "external_order_id": "partner-order-1",
        "external_dispute_id": "ticket-555",
        "reason": "Invalid credentials",
        "items": ["login:password"],
    }
    assert str(calls[1].url).endswith("/disputes?status=pending&page=1&size=20")
    assert str(calls[2].url) == "https://example.test/api/v1/provider/disputes/55"


@pytest.mark.asyncio
async def test_surfaces_dispute_business_errors_as_non_retryable_typed_errors() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response(
            {
                "error": {
                    "code": "duplicate_dispute_account",
                    "message": "Account already disputed",
                }
            },
            status_code=409,
            headers={"x-request-id": "req_duplicate_dispute"},
        )

    client, http_client = make_client(handler)
    try:
        with pytest.raises(DatamollApiError) as captured:
            await client.create_dispute(
                {
                    "external_order_id": "partner-order-1",
                    "external_dispute_id": "ticket-duplicate",
                    "reason": "Invalid credentials",
                    "items": ["login:password"],
                }
            )
    finally:
        await http_client.aclose()

    assert captured.value.code == "duplicate_dispute_account"
    assert captured.value.request_id == "req_duplicate_dispute"
    assert captured.value.retryable is False


@pytest.mark.asyncio
async def test_polls_paginated_orders_and_forwards_every_item() -> None:
    urls: list[str] = []
    seen_items: list[object] = []

    def handler(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        if len(urls) == 1:
            return json_response(
                order_list_payload(
                    items=[order_summary(1)], has_more=True, next_after_id=1, limit=1
                ),
                headers={"x-request-id": "req_page_1"},
            )

        return json_response(
            order_list_payload(
                items=[order_summary(2)], has_more=False, next_after_id=None, limit=1
            ),
            headers={"x-request-id": "req_page_2"},
        )

    client, http_client = make_client(
        handler, base_url="https://example.test/api/v1/provider"
    )
    try:
        result = await client.poll_orders(
            {"created_from": "2026-05-21T00:00:00Z", "limit": 1},
            PollOptions(on_item=lambda item, page: seen_items.append(item)),
        )
    finally:
        await http_client.aclose()

    assert result.cycles == 1
    assert result.pages == 2
    assert result.items == 2
    assert result.last_request_id == "req_page_2"
    assert seen_items == [order_summary(1), order_summary(2)]
    assert "after_id=1" in urls[1]


@pytest.mark.asyncio
async def test_retries_rate_limited_polling_pages_and_sleeps_before_exhausted_next_page() -> (
    None
):
    urls: list[str] = []
    sleeps: list[float] = []
    rate_events: list[dict[str, object]] = []
    checkpoints: list[dict[str, object]] = []
    responses = [
        json_response(
            {"error": {"code": "rate_limited", "message": "Too many requests"}},
            status_code=429,
            headers={"x-request-id": "req_rate", "retry-after": "2"},
        ),
        json_response(
            order_list_payload(
                items=[order_summary(1)], has_more=True, next_after_id=1, limit=1
            ),
            headers={
                "x-request-id": "req_page_1",
                "ratelimit-remaining": "0",
                "ratelimit-reset": "3",
            },
        ),
        json_response(
            order_list_payload(
                items=[order_summary(2)], has_more=False, next_after_id=None, limit=1
            ),
            headers={
                "x-request-id": "req_page_2",
                "ratelimit-remaining": "10",
                "ratelimit-reset": "0",
            },
        ),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        return responses.pop(0)

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    client, http_client = make_client(
        handler, base_url="https://example.test/api/v1/provider"
    )
    try:
        result = await client.poll_orders(
            {"limit": 1},
            PollOptions(
                sleep=sleep,
                on_rate_limit=lambda event: rate_events.append(
                    {
                        "reason": event.reason,
                        "delay": event.delay,
                        "attempt": event.attempt,
                        "request_id": event.request_id,
                    }
                ),
                on_checkpoint=lambda checkpoint, page: checkpoints.append(
                    {
                        "pages": checkpoint.pages,
                        "next_after_id": checkpoint.next_after_id,
                    }
                ),
            ),
        )
    finally:
        await http_client.aclose()

    assert result.cycles == 1
    assert result.pages == 2
    assert result.items == 2
    assert result.rate_limit_retries == 1
    assert result.rate_limit_sleeps == 2
    assert result.rate_limit_sleep == 5
    assert result.stopped_reason == "completed"
    assert result.started_at
    assert result.finished_at
    assert sleeps == [2, 3]
    assert rate_events == [
        {
            "reason": "retry-after",
            "delay": 2,
            "attempt": 1,
            "request_id": "req_rate",
        },
        {"reason": "reset", "delay": 3, "attempt": 2, "request_id": "req_page_1"},
    ]
    assert checkpoints == [
        {"pages": 1, "next_after_id": 1},
        {"pages": 2, "next_after_id": None},
    ]
    assert urls[0] == urls[1]
    assert "after_id=1" in urls[2]


@pytest.mark.asyncio
async def test_does_not_hide_rate_limit_failures_when_polling_retry_budget_is_exhausted() -> (
    None
):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return json_response(
            {"error": {"code": "rate_limited", "message": "Too many requests"}},
            status_code=429,
            headers={"x-request-id": "req_rate", "retry-after": "1"},
        )

    async def sleep(delay: float) -> None:
        raise AssertionError("sleep should not be called")

    client, http_client = make_client(handler)
    try:
        with pytest.raises(DatamollApiError) as captured:
            await client.poll_orders(
                {}, PollOptions(max_rate_limit_retries=0, sleep=sleep)
            )
    finally:
        await http_client.aclose()

    assert captured.value.code == "rate_limited"
    assert captured.value.request_id == "req_rate"
    assert calls == 1


@pytest.mark.asyncio
async def test_uses_conservative_fallback_when_rate_limited_polling_lacks_retry_after() -> (
    None
):
    sleeps: list[float] = []
    responses = [
        json_response(
            {"error": {"code": "rate_limited", "message": "Too many requests"}},
            status_code=429,
            headers={"x-request-id": "req_rate"},
        ),
        json_response(
            order_list_payload(items=[], has_more=False, next_after_id=None, limit=100),
            headers={"x-request-id": "req_page"},
        ),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return responses.pop(0)

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    client, http_client = make_client(handler)
    try:
        result = await client.poll_orders({}, PollOptions(sleep=sleep))
    finally:
        await http_client.aclose()

    assert result.rate_limit_retries == 1
    assert result.rate_limit_sleeps == 1
    assert result.rate_limit_sleep == 60
    assert sleeps == [60]


@pytest.mark.asyncio
async def test_fails_fast_when_required_rate_limit_sleep_exceeds_polling_cap() -> None:
    client, http_client = make_client(
        lambda request: json_response(
            order_list_payload(
                items=[order_summary(1)], has_more=True, next_after_id=1
            ),
            headers={
                "x-request-id": "req_page_1",
                "ratelimit-remaining": "0",
                "ratelimit-reset": "10",
            },
        )
    )
    try:
        with pytest.raises(DatamollApiError) as captured:
            await client.poll_orders(
                {}, PollOptions(max_rate_limit_sleep=1, sleep=lambda delay: None)
            )
    finally:
        await http_client.aclose()

    assert captured.value.code == "rate_limit_sleep_exceeded"
    assert captured.value.request_id == "req_page_1"


@pytest.mark.asyncio
async def test_polls_with_string_next_after_id_from_lenient_json_serializers() -> None:
    urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        if len(urls) == 1:
            return json_response(
                order_list_payload(
                    items=[order_summary(1)], has_more=True, next_after_id="1"
                ),
                headers={"x-request-id": "req_page_1"},
            )

        return json_response(
            order_list_payload(items=[], has_more=False, next_after_id=None),
            headers={"x-request-id": "req_page_2"},
        )

    client, http_client = make_client(
        handler, base_url="https://example.test/api/v1/provider"
    )
    try:
        result = await client.poll_orders({}, PollOptions())
    finally:
        await http_client.aclose()

    assert result.pages == 2
    assert result.next_after_id is None
    assert "after_id=1" in urls[1]


@pytest.mark.asyncio
async def test_stops_malformed_pagination_loops_at_max_pages_per_cycle() -> None:
    client, http_client = make_client(
        lambda request: json_response(
            order_list_payload(
                items=[order_summary(1)], has_more=True, next_after_id=1
            ),
            headers={"x-request-id": "req_loop"},
        )
    )
    try:
        with pytest.raises(DatamollApiError) as captured:
            await client.poll_orders({}, PollOptions(max_pages_per_cycle=2))
    finally:
        await http_client.aclose()

    assert captured.value.code == "pagination_limit_exceeded"
    assert captured.value.request_id == "req_loop"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ([], "must be a JSON object"),
        (
            {"items": None, "has_more": "yes", "next_after_id": None},
            "has_more must be a boolean",
        ),
        (
            {"items": {"order_id": 1}, "has_more": False, "next_after_id": None},
            "items must be a list",
        ),
        (
            {"items": [], "has_more": True, "next_after_id": None},
            "requires next_after_id",
        ),
        (
            {"items": [], "has_more": True, "next_after_id": "abc"},
            "requires next_after_id",
        ),
    ],
)
async def test_turns_malformed_paginated_responses_into_typed_errors(
    payload: object, message: str
) -> None:
    client, http_client = make_client(
        lambda request: json_response(payload, headers={"x-request-id": "req_invalid"}),
        validate_responses=False,
    )
    try:
        with pytest.raises(DatamollApiError) as captured:
            await client.poll_orders({}, PollOptions())
    finally:
        await http_client.aclose()

    assert captured.value.code == "invalid_response"
    assert captured.value.request_id == "req_invalid"
    assert message in captured.value.message


@pytest.mark.asyncio
async def test_rejects_ambiguous_wait_for_order_locators_before_http_calls() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return json_response({})

    client, http_client = make_client(handler)
    try:
        with pytest.raises(ValueError, match="Provide exactly one order locator"):
            await client.wait_for_order(
                {"order_id": 1, "external_order_id": "partner-order-5"}
            )
    finally:
        await http_client.aclose()

    assert calls == 0


# --- Retry-After parsing ---------------------------------------------------


@contextmanager
def local_timezone(zone: str) -> Iterator[None]:
    """Runs the block with this process in another local timezone."""
    previous = os.environ.get("TZ")
    os.environ["TZ"] = zone
    time.tzset()
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = previous
        time.tzset()


needs_tzset = pytest.mark.skipif(
    not hasattr(time, "tzset"), reason="changing the local timezone needs time.tzset()"
)


def test_reads_retry_after_seconds_with_surrounding_whitespace() -> None:
    def error(retry_after: str) -> DatamollApiError:
        return DatamollApiError(
            status_code=429,
            code="rate_limited",
            message="Too many requests",
            request_id="req_ws",
            retry_after=retry_after,
        )

    assert get_datamoll_retry_after_seconds(error(" 30 "), 5.0) == 30.0
    assert get_datamoll_retry_after_seconds(error("  "), 5.0) == 5.0
    # Not HTTP numbers, although float() would take them.
    assert get_datamoll_retry_after_seconds(error("inf"), 5.0) == 5.0
    assert get_datamoll_retry_after_seconds(error("nan"), 5.0) == 5.0
    assert get_datamoll_retry_after_seconds(error("-3"), 5.0) == 5.0


@needs_tzset
def test_reads_an_http_date_retry_after_as_gmt_in_any_local_timezone() -> None:
    for zone in ("Asia/Shanghai", "America/New_York", "UTC"):
        with local_timezone(zone):
            retry_at = datetime.now(UTC) + timedelta(seconds=120)
            for text in (
                format_datetime(retry_at, usegmt=True),
                # The zone-less forms are GMT too.
                format_datetime(retry_at.replace(tzinfo=None)),
                time.asctime(retry_at.timetuple()),
            ):
                error = DatamollApiError(
                    status_code=503,
                    code="http_503",
                    message="Unavailable",
                    request_id="req_date",
                    retry_after=text,
                )
                seconds = get_datamoll_retry_after_seconds(error, 5.0)
                assert 115.0 <= seconds <= 120.0, f"{zone} {text!r}: {seconds}"


# --- create_order_with_recovery outcomes against Core responses ------------


class Scripted:
    """Mock transport handler answering requests from a script, in order."""

    def __init__(
        self,
        steps: list[httpx.Response | Exception] | None = None,
        *,
        respond: Callable[[httpx.Request], httpx.Response] | None = None,
    ) -> None:
        self.steps = list(steps or [])
        self.respond = respond
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.steps:
            step = self.steps.pop(0)
            if isinstance(step, Exception):
                raise step
            return step
        if self.respond is not None:
            return self.respond(request)
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    @property
    def methods(self) -> list[str]:
        return [request.method for request in self.requests]

    def sent_dispute_items(self) -> list[list[str]]:
        return [
            json.loads(request.content)["items"]
            for request in self.requests
            if request.method == "POST"
        ]


@asynccontextmanager
async def scripted_client(script: Scripted) -> AsyncIterator[DatamollProviderClient]:
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(script))
    try:
        yield DatamollProviderClient(
            provider_key="key:secret",
            base_url="https://example.test/api/v1/provider",
            http_client=http_client,
        )
    finally:
        await http_client.aclose()


async def no_sleep(seconds: float) -> None:
    return None


def recording_sleep(sleeps: list[float]) -> Callable[[float], object]:
    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    return sleep


def processing_response(
    details: dict[str, object] | None = None, retry_after: str = "2"
) -> httpx.Response:
    return json_response(
        {
            "error": {
                "code": "order_processing",
                "message": "Order is processing",
                "details": details or {},
            }
        },
        status_code=202,
        headers={"retry-after": retry_after, "x-request-id": "req_processing"},
    )


def terminal_operation_response(
    code: str, error_code: str, status: str = "rejected"
) -> httpx.Response:
    """The 409 body Core returns for an operation that ended without an order."""
    return json_response(
        {
            "error": {
                "code": code,
                "message": "Order did not complete",
                "details": {
                    "operation_id": 77,
                    "status": status,
                    "error_code": error_code,
                    "external_order_id": "partner-order-40",
                    "retry": "contact_support",
                },
            }
        },
        status_code=409,
        headers={"x-request-id": f"req_{code}"},
    )


def order_request(external_order_id: str, quantity: int = 1) -> dict[str, object]:
    return {
        "product_id": 5,
        "quantity": quantity,
        "external_order_id": external_order_id,
    }


@pytest.mark.asyncio
async def test_waits_out_an_order_that_the_recovery_lookup_finds_still_processing() -> (
    None
):
    script = Scripted(
        [
            httpx.ConnectError("connection reset"),
            json_response(
                order_payload(
                    order_id=30,
                    external_order_id="partner-order-30",
                    status="processing",
                ),
                headers={"x-request-id": "req_lookup"},
            ),
            json_response(
                order_payload(order_id=30, external_order_id="partner-order-30"),
                headers={"x-request-id": "req_final"},
            ),
        ]
    )
    async with scripted_client(script) as client:
        order = await client.create_order_with_recovery(
            order_request("partner-order-30"),
            CreateOrderWithRecoveryOptions(sleep=no_sleep),
        )

    assert order.data["status"] == "fulfilled"
    assert order.request_id == "req_final"
    assert script.methods == ["POST", "GET", "GET"]


@pytest.mark.asyncio
async def test_a_recovery_lookup_answering_202_switches_to_waiting_even_on_the_last_attempt() -> (
    None
):
    sleeps: list[float] = []
    script = Scripted(
        [
            httpx.ReadTimeout("timed out"),
            processing_response({"status": "processing"}),
            json_response(
                order_payload(order_id=31, external_order_id="partner-order-31"),
                headers={"x-request-id": "req_final"},
            ),
        ]
    )
    async with scripted_client(script) as client:
        order = await client.create_order_with_recovery(
            order_request("partner-order-31"),
            CreateOrderWithRecoveryOptions(
                max_attempts=1, sleep=recording_sleep(sleeps)
            ),
        )

    assert order.data["order_id"] == 31
    assert script.methods == ["POST", "GET", "GET"]
    assert sleeps == [2.0]


@pytest.mark.asyncio
async def test_processing_that_outlives_the_wait_ends_in_a_retryable_wait_timeout_with_the_last_observation() -> (
    None
):
    script = Scripted(
        respond=lambda request: processing_response(
            {
                "status": "processing",
                "requested_quantity": 100,
                "delivered_quantity": 47,
            }
        )
    )
    async with scripted_client(script) as client:
        with pytest.raises(DatamollApiError, match="may still complete") as captured:
            await client.create_order_with_recovery(
                order_request("partner-order-32", quantity=100),
                CreateOrderWithRecoveryOptions(
                    processing_max_attempts=2, sleep=no_sleep
                ),
            )

    error = captured.value
    assert error.code == "wait_timeout"
    assert is_retryable_datamoll_error(error), "wait_timeout must be retryable"
    assert error.request_id == "req_processing"
    assert get_datamoll_retry_after_seconds(error) == 2.0
    assert error.details == {
        "locator": {"external_order_id": "partner-order-32"},
        "attempts": 2,
        "last_status_code": 202,
        "last_error_code": "order_processing",
        "last_order_status": None,
        "requested_quantity": 100,
        "delivered_quantity": 47,
    }
    assert isinstance(error.__cause__, DatamollApiError)
    assert script.methods == ["POST", "GET", "GET"]


@pytest.mark.asyncio
async def test_wait_for_order_reports_a_still_processing_order_in_wait_timeout_details() -> (
    None
):
    script = Scripted(
        respond=lambda request: json_response(
            order_payload(
                order_id=33, external_order_id="partner-order-33", status="processing"
            ),
            headers={"x-request-id": "req_still"},
        )
    )
    async with scripted_client(script) as client:
        with pytest.raises(DatamollApiError) as captured:
            await client.wait_for_order(
                {"external_order_id": "partner-order-33"},
                WaitForOrderOptions(interval=0, max_attempts=2),
            )

    error = captured.value
    assert error.code == "wait_timeout"
    assert error.details["last_status_code"] == 200
    assert error.details["last_order_status"] == "processing"
    assert error.details["last_error_code"] is None
    assert error.request_id == "req_still"
    assert error.__cause__ is None


@pytest.mark.asyncio
async def test_caps_every_pause_including_a_long_retry_after_by_the_time_left() -> None:
    sleeps: list[float] = []
    script = Scripted(
        [
            processing_response({}, "120"),
            json_response(
                order_payload(order_id=34, external_order_id="partner-order-34")
            ),
        ]
    )
    async with scripted_client(script) as client:
        order = await client.create_order_with_recovery(
            order_request("partner-order-34"),
            CreateOrderWithRecoveryOptions(
                processing_timeout=5.0,
                processing_max_attempts=1,
                sleep=recording_sleep(sleeps),
            ),
        )

    assert order.data["status"] == "fulfilled"
    assert len(sleeps) == 1
    assert 4.0 < sleeps[0] <= 5.0, f"Expected a pause capped at 5 s, got {sleeps[0]}"


@pytest.mark.asyncio
async def test_a_rate_limited_post_is_retried_after_retry_after_without_an_order_lookup() -> (
    None
):
    sleeps: list[float] = []
    script = Scripted(
        [
            json_response(
                {"error": {"code": "429", "message": "Too many requests"}},
                status_code=429,
                headers={"retry-after": "3"},
            ),
            json_response(
                order_payload(order_id=35, external_order_id="partner-order-35"),
                status_code=201,
                headers={"x-request-id": "req_created"},
            ),
        ]
    )
    async with scripted_client(script) as client:
        order = await client.create_order_with_recovery(
            order_request("partner-order-35"),
            CreateOrderWithRecoveryOptions(sleep=recording_sleep(sleeps)),
        )

    assert order.request_id == "req_created"
    assert script.methods == ["POST", "POST"]
    assert sleeps == [3.0]
    assert script.requests[0].content == script.requests[1].content
    assert script.requests[1].headers["idempotency-key"] == "partner-order-35"


@pytest.mark.parametrize(
    ("status_code", "code", "details", "retryable"),
    [
        (0, "timeout", None, True),
        (0, "network_error", None, True),
        (0, "wait_timeout", None, True),
        (202, "order_processing", {"status": "processing"}, True),
        (
            503,
            "order_processing_pending",
            {"status": "processing", "retry": "same_idempotency_key"},
            True,
        ),
        (503, "order_timeout", {"retry": "same_idempotency_key"}, True),
        (503, "order_timeout", {"retry": "new_idempotency_key"}, False),
        (503, "provider_busy", None, True),
        (409, "order_manual_review", {"retry": "contact_support"}, True),
        (409, "order_result_unavailable", None, True),
        (409, "order_rejected", {"error_code": "product_unavailable"}, False),
        (409, "order_failed", {"error_code": "provider_busy"}, False),
        (409, "out_of_stock", None, False),
        (409, "product_unavailable", None, False),
        (402, "insufficient_balance", None, False),
        (422, "idempotency_mismatch", None, False),
        (404, "order_not_found", None, False),
        (429, "429", None, True),
        (429, "rate_limited", None, True),
        (500, "INTERNAL_SERVER_ERROR", None, True),
        (200, "order_not_delivered", None, False),
    ],
)
def test_classifies_core_purchase_outcomes_into_retry_later_and_final(
    status_code: int, code: str, details: dict[str, object] | None, retryable: bool
) -> None:
    error = DatamollApiError(
        status_code=status_code,
        code=code,
        message="message",
        request_id="req",
        details=details,
    )
    assert is_retryable_datamoll_error(error) is retryable


@pytest.mark.asyncio
async def test_a_manual_review_answer_to_post_is_reported_at_once_as_retry_later() -> (
    None
):
    script = Scripted(
        [
            terminal_operation_response(
                "order_manual_review",
                "external_supplier_manual_review",
                "manual_review",
            )
        ]
    )
    async with scripted_client(script) as client:
        with pytest.raises(DatamollApiError) as captured:
            await client.create_order_with_recovery(
                order_request("partner-order-40"),
                CreateOrderWithRecoveryOptions(sleep=no_sleep),
            )

    error = captured.value
    assert error.code == "order_manual_review"
    assert is_retryable_datamoll_error(error), "manual review is not final"
    assert error.details["error_code"] == "external_supplier_manual_review"
    assert script.methods == ["POST"]


@pytest.mark.asyncio
async def test_manual_review_met_while_waiting_stops_the_wait_at_once() -> None:
    script = Scripted(
        [
            processing_response({"status": "accepted"}),
            terminal_operation_response(
                "order_manual_review",
                "provider_purchase_retry_exhausted",
                "manual_review",
            ),
            json_response(
                order_payload(order_id=40, external_order_id="partner-order-40")
            ),
        ]
    )
    async with scripted_client(script) as client:
        with pytest.raises(DatamollApiError) as captured:
            await client.create_order_with_recovery(
                order_request("partner-order-40"),
                CreateOrderWithRecoveryOptions(
                    processing_max_attempts=5, sleep=no_sleep
                ),
            )

    assert captured.value.code == "order_manual_review"
    assert script.methods == ["POST", "GET"]


@pytest.mark.asyncio
async def test_a_rejection_after_acceptance_ends_the_wait_as_a_final_error() -> None:
    script = Scripted(
        [
            processing_response({"status": "processing"}),
            terminal_operation_response("order_rejected", "external_supplier_rejected"),
        ]
    )
    async with scripted_client(script) as client:
        with pytest.raises(DatamollApiError) as captured:
            await client.create_order_with_recovery(
                order_request("partner-order-40"),
                CreateOrderWithRecoveryOptions(
                    processing_max_attempts=5, sleep=no_sleep
                ),
            )

    error = captured.value
    assert error.code == "order_rejected"
    assert error.status_code == 409
    assert not is_retryable_datamoll_error(error), "order_rejected is final"
    assert error.details["error_code"] == "external_supplier_rejected"
    assert script.methods == ["POST", "GET"]


@pytest.mark.asyncio
async def test_order_timeout_that_spent_the_id_is_final_and_not_repeated() -> None:
    script = Scripted(
        [
            json_response(
                {
                    "error": {
                        "code": "order_timeout",
                        "message": "Order was not completed within the synchronous deadline and will not be charged later.",
                        "details": {"retry": "new_idempotency_key"},
                    }
                },
                status_code=503,
                headers={"x-request-id": "req_spent"},
            )
        ]
    )
    async with scripted_client(script) as client:
        with pytest.raises(DatamollApiError) as captured:
            await client.create_order_with_recovery(
                order_request("partner-order-41"),
                CreateOrderWithRecoveryOptions(sleep=no_sleep),
            )

    assert captured.value.code == "order_timeout"
    assert not is_retryable_datamoll_error(
        captured.value
    ), "a spent id must not be retried"
    assert script.methods == ["POST"]


@pytest.mark.asyncio
async def test_order_timeout_with_an_unknown_result_is_looked_up_and_retried_with_the_same_id() -> (
    None
):
    script = Scripted(
        [
            json_response(
                {
                    "error": {
                        "code": "order_timeout",
                        "message": "Order processing exceeded the time limit; final status is unknown.",
                        "details": {"retry": "same_idempotency_key"},
                    }
                },
                status_code=503,
                headers={"retry-after": "2"},
            ),
            json_response(
                {
                    "error": {
                        "code": "order_not_found",
                        "message": "Order not found",
                        "details": None,
                    }
                },
                status_code=404,
            ),
            json_response(
                order_payload(order_id=42, external_order_id="partner-order-42"),
                status_code=201,
                headers={"x-request-id": "req_created"},
            ),
        ]
    )
    async with scripted_client(script) as client:
        order = await client.create_order_with_recovery(
            order_request("partner-order-42"),
            CreateOrderWithRecoveryOptions(sleep=no_sleep),
        )

    assert order.request_id == "req_created"
    assert script.methods == ["POST", "GET", "POST"]
    assert script.requests[2].headers["idempotency-key"] == "partner-order-42"


@pytest.mark.asyncio
async def test_order_processing_pending_is_waited_out_like_order_processing() -> None:
    script = Scripted(
        [
            json_response(
                {
                    "error": {
                        "code": "order_processing_pending",
                        "message": "Order is still processing",
                        "details": {
                            "status": "processing",
                            "external_order_id": "partner-order-43",
                            "retry": "same_idempotency_key",
                        },
                    }
                },
                status_code=503,
                headers={"retry-after": "2"},
            ),
            processing_response({"status": "processing"}),
            json_response(
                order_payload(order_id=43, external_order_id="partner-order-43"),
                headers={"x-request-id": "req_final"},
            ),
        ]
    )
    async with scripted_client(script) as client:
        order = await client.create_order_with_recovery(
            order_request("partner-order-43"),
            CreateOrderWithRecoveryOptions(
                max_attempts=1, lookup_after_failure=False, sleep=no_sleep
            ),
        )

    assert order.request_id == "req_final"
    assert script.methods == ["POST", "GET", "GET"]


@pytest.mark.asyncio
async def test_a_cancelled_or_refunded_order_is_never_returned_as_delivered() -> None:
    cancelled = {
        **order_payload(
            order_id=44, external_order_id="partner-order-44", status="cancelled"
        ),
        "payment_status": "refunded",
        "items": [],
    }
    script = Scripted(
        [
            json_response(
                cancelled, status_code=201, headers={"x-request-id": "req_cancelled"}
            )
        ]
    )
    async with scripted_client(script) as client:
        with pytest.raises(DatamollApiError, match="nothing to deliver") as captured:
            await client.create_order_with_recovery(order_request("partner-order-44"))

    error = captured.value
    assert error.code == "order_not_delivered"
    assert not is_retryable_datamoll_error(error)
    assert error.details == {
        "order_id": 44,
        "status": "cancelled",
        "payment_status": "refunded",
    }
    assert (
        "items" not in error.response_body
    ), "credentials must not travel in the error"
    assert error.request_id == "req_cancelled"

    lookup = Scripted([json_response(cancelled)])
    async with scripted_client(lookup) as client:
        order = await client.wait_for_order(
            {"external_order_id": "partner-order-44"},
            WaitForOrderOptions(max_attempts=1),
        )
    assert (
        order.data["status"] == "cancelled"
    ), "wait_for_order still returns the final order as is"


@pytest.mark.asyncio
async def test_rejects_order_ids_that_datamoll_could_not_look_up_again() -> None:
    script = Scripted(respond=lambda request: json_response(order_payload()))
    async with scripted_client(script) as client:
        with pytest.raises(ValueError, match="must not contain"):
            await client.create_order_with_recovery(order_request("shop/10001"))
        with pytest.raises(ValueError, match="must not contain"):
            await client.get_order_by_external_id("shop/10001")
        with pytest.raises(ValueError, match="whitespace"):
            await client.create_order(order_request(" order-1"))
        with pytest.raises(ValueError, match="at most 255"):
            await client.create_dispute(
                {"reason": "Invalid", "external_order_id": "order-1"},
                RequestOptions(idempotency_key="k" * 256),
            )

    assert script.requests == []


@pytest.mark.asyncio
async def test_rejects_header_values_httpx_cannot_send_before_any_request() -> None:
    # httpx refuses line breaks, NUL and leading or trailing spaces with an
    # error that used to surface as a retryable network_error, and servers
    # answer 400 to other control characters.
    script = Scripted()
    dispute = {"external_order_id": "order-1", "reason": "x"}
    async with scripted_client(script) as client:
        for call, field in [
            (
                lambda: client.create_dispute(
                    {**dispute, "external_dispute_id": "spor\r\nX-Evil: 1"}
                ),
                "external_dispute_id",
            ),
            (
                lambda: client.create_order(
                    order_request("order-1"), RequestOptions(idempotency_key="key\x01")
                ),
                "idempotency_key",
            ),
            (
                lambda: client.get_balance(RequestOptions(request_id="req\x00")),
                "request_id",
            ),
        ]:
            with pytest.raises(ValueError, match=f"^{field} must be ASCII") as captured:
                await call()
            assert "control characters" in str(captured.value)

        for value in (" shop", "a\x7fb", "a\x0cb"):
            with pytest.raises(
                ValueError, match="Invalid HTTP header value for X-Shop"
            ):
                await client.get_balance(RequestOptions(headers={"X-Shop": value}))

    assert script.requests == []

    # Spaces and tabs between characters still go out, and the SDK's own
    # values are stripped before they are sent.
    script = Scripted(respond=lambda request: json_response(balance_payload()))
    async with scripted_client(script) as client:
        await client.get_balance(
            RequestOptions(request_id=" req a\tb ", headers={"X-Shop": "My shop"})
        )
    assert script.requests[0].headers["x-request-id"] == "req a\tb"
    assert script.requests[0].headers["x-shop"] == "My shop"


@pytest.mark.asyncio
async def test_rejects_non_ascii_header_values_before_any_request() -> None:
    header_rule = "HTTP header values must be ASCII"
    script = Scripted()
    async with scripted_client(script) as client:
        for call, field in [
            (
                lambda: client.create_order(order_request("заказ-1")),
                "external_order_id",
            ),
            (
                lambda: client.create_order_with_recovery(order_request("заказ-1")),
                "external_order_id",
            ),
            (
                lambda: client.create_order(
                    order_request("order-1"), RequestOptions(idempotency_key="ключ-1")
                ),
                "idempotency_key",
            ),
            (
                lambda: client.create_order_with_recovery(
                    order_request("order-1"),
                    CreateOrderWithRecoveryOptions(idempotency_key="ключ-1"),
                ),
                "idempotency_key",
            ),
            (
                lambda: client.create_dispute(
                    {
                        "external_order_id": "order-1",
                        "external_dispute_id": "спор-1",
                        "reason": "x",
                    }
                ),
                "external_dispute_id",
            ),
            (
                lambda: client.create_dispute(
                    {"external_order_id": "order-1", "reason": "x"},
                    RequestOptions(idempotency_key="ключ-1"),
                ),
                "idempotency_key",
            ),
            (
                lambda: client.get_balance(RequestOptions(request_id="запрос-1")),
                "request_id",
            ),
        ]:
            with pytest.raises(ValueError, match=f"^{field} must be ASCII") as captured:
                await call()
            assert type(captured.value) is ValueError, "not httpx's UnicodeEncodeError"
            assert header_rule in str(captured.value)

        for call in (
            lambda: client.get_balance(RequestOptions(headers={"X-Shop": "Магазин"})),
            lambda: client.forward_dispute(
                {
                    "ticket_id": "t",
                    "external_order_id": "shop-70",
                    "reason": "x",
                    "lines": None,
                },
                RequestOptions(headers={"X-Shop": "Магазин"}),
            ),
        ):
            with pytest.raises(ValueError, match="X-Shop") as captured:
                await call()
            assert type(captured.value) is ValueError
            assert header_rule in str(captured.value)

    assert script.requests == []

    http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: json_response({}))
    )
    try:
        for kwargs, field in [
            ({"provider_key": "ключ:секрет"}, "provider_key"),
            ({"api_key": "ключ", "api_secret": "secret"}, "api_key/api_secret"),
            ({"provider_key": "key:secret", "user_agent": "бот/1.0"}, "user_agent"),
        ]:
            with pytest.raises(ValueError, match=f"^{field} must be ASCII"):
                DatamollProviderClient(http_client=http_client, **kwargs)
    finally:
        await http_client.aclose()

    # Values that travel in the URL or the JSON body may be any text.
    script = Scripted(
        respond=lambda request: json_response(
            order_payload(order_id=45, external_order_id="заказ 1")
        )
    )
    async with scripted_client(script) as client:
        await client.get_order_by_external_id("заказ 1")
        await client.create_order(
            order_request("заказ 1"), RequestOptions(idempotency_key="order-key-45")
        )
    assert str(script.requests[0].url).endswith(
        "/orders/by-external-id/%D0%B7%D0%B0%D0%BA%D0%B0%D0%B7%201"
    )
    assert json.loads(script.requests[1].content)["external_order_id"] == "заказ 1"
    assert script.requests[1].headers["idempotency-key"] == "order-key-45"


@pytest.mark.asyncio
async def test_create_dispute_rejects_payloads_datamoll_would_misread() -> None:
    script = Scripted()
    async with scripted_client(script) as client:
        for payload, message in [
            (
                {"order_id": 1, "external_order_id": "order-1", "reason": "x"},
                "exactly one of order_id or external_order_id",
            ),
            ({"reason": "x"}, "exactly one of order_id or external_order_id"),
            # Datamoll strips the reason with str.strip() and answers 422.
            (
                {"external_order_id": "order-1", "reason": " \u3000\n\xa0 "},
                "reason must be a non-empty string",
            ),
            (
                {"external_order_id": "order-1", "reason": "x", "items": []},
                "omit items to dispute the whole order",
            ),
            (
                {
                    "external_order_id": "order-1",
                    "reason": "x",
                    "items": ["a:b", "a:b"],
                },
                "must not repeat a line",
            ),
            (
                {
                    "external_order_id": "order-1",
                    "reason": "x",
                    "items": ["a" * 65_537],
                },
                "up to 65536 bytes",
            ),
            (
                {"external_order_id": "order-1", "reason": "我" * 5_001},
                "at most 5000 characters",
            ),
            (
                {"external_order_id": "我" * 256, "reason": "x"},
                "at most 255 characters",
            ),
        ]:
            with pytest.raises(ValueError, match=message):
                await client.create_dispute(payload)

        # Limits count characters, as Datamoll does, not bytes.
        with pytest.raises(AssertionError, match="unexpected request"):
            await client.create_dispute(
                {
                    "external_order_id": "我" * 255,
                    "reason": "我" * 5_000,
                    "items": ["a" * 65_536],
                }
            )

    assert script.methods == ["POST"]


# --- forward_dispute / refresh_disputes -------------------------------------

LINE_A = "alpha_user:Pass-A|a@example.test"
LINE_B = "bravo_user:Pass-B|b@example.test"
LINE_C = "charlie_user:Pass-C|c@example.test"

FORWARDED = DatamollDisputeForwardResult.LINE_FORWARDED
ALREADY_DISPUTED = DatamollDisputeForwardResult.LINE_ALREADY_DISPUTED
ALREADY_REFUNDED = DatamollDisputeForwardResult.LINE_ALREADY_REFUNDED
NOT_ACCEPTED = DatamollDisputeForwardResult.LINE_NOT_ACCEPTED
LINE_WINDOW_EXPIRED = DatamollDisputeForwardResult.LINE_WINDOW_EXPIRED


def ago(**delta: float) -> datetime:
    return datetime.now(UTC) - timedelta(**delta)


def utc_text(moment: datetime, *, zone: bool = True) -> str:
    text = moment.strftime("%Y-%m-%dT%H:%M:%S")
    return f"{text}Z" if zone else text


def delivered_order(
    items: list[str], created_at: datetime | None = None
) -> dict[str, object]:
    """A delivered Datamoll order as GET /orders/by-external-id returns it."""
    return {
        "order_id": 70,
        "external_order_id": "shop-70",
        "status": "fulfilled",
        "payment_status": "paid",
        "product_id": 5,
        "quantity": len(items),
        "unit_price": "1.00",
        "total_amount": f"{len(items)}.00",
        "currency": "USD",
        "items": list(items),
        "created_at": utc_text(
            created_at if created_at is not None else ago(minutes=1)
        ),
        "reused_existing": False,
    }


def dispute_for(
    dispute_id: int,
    lines: list[str],
    status: str = "pending",
    external_id: str | None = None,
    item_statuses: list[str] | None = None,
    created_at: datetime | None = None,
) -> dict[str, object]:
    """A dispute as Datamoll returns it, one item per line.

    Like Datamoll, its timestamps carry no zone.
    """
    created = utc_text(
        created_at if created_at is not None else datetime.now(UTC), zone=False
    )
    items = [
        {
            "id": dispute_id * 100 + index,
            "product_id": 5,
            "status": item_statuses[index]
            if item_statuses is not None and index < len(item_statuses)
            else status,
            "resolution": None,
            "partner_refund_amount": "1.00",
            "submitted_preview": dispute_lines.preview(line),
            "created_at": created,
            "resolved_at": None,
        }
        for index, line in enumerate(lines)
    ]
    return {
        **dispute_payload(
            dispute_id=dispute_id, external_dispute_id=external_id, status=status
        ),
        "order_id": 70,
        "external_order_id": "shop-70",
        "requested_count": len(lines),
        "matched_count": len(lines),
        "created_at": created,
        "items": items,
    }


def dispute_list(
    disputes: list[dict[str, object]], total: int | None = None
) -> httpx.Response:
    return json_response(
        {
            "items": disputes,
            "total": len(disputes) if total is None else total,
            "page": 1,
            "size": 100,
        }
    )


def dispute_error(
    code: str, status_code: int = 409, details: dict[str, object] | None = None
) -> httpx.Response:
    return json_response(
        {"error": {"code": code, "message": code, "details": details}},
        status_code=status_code,
        headers={"x-request-id": f"req_{code}"},
    )


def own_dispute_id(ticket_id: str, lines: list[str]) -> str:
    return dispute_lines.dispute_id(ticket_id, lines)


def rows_of(result: DatamollDisputeForwardResult) -> list[tuple[str, str, int | None]]:
    return [(row.line, row.status, row.dispute_id) for row in result.lines]


def statuses_of(result: DatamollDisputeForwardResult) -> list[str]:
    return [row.status for row in result.lines]


async def forward(
    script: Scripted, request: dict[str, object]
) -> DatamollDisputeForwardResult:
    async with scripted_client(script) as client:
        return await client.forward_dispute(request)  # type: ignore[arg-type]


def test_dispute_line_keys_survive_storefront_reformatting_but_not_a_changed_value() -> (
    None
):
    key = dispute_lines.key
    assert key("user:Pass|mail@x.test") == key(" user | Pass ; mail@x.test\n")
    assert key("user:Pass|mail@x.test") == key("user----Pass----mail@x.test")
    assert key("user:Pass|mail@x.test") == key("user\tPass,mail@x.test")
    assert key("user:Pass") != key("user:pass"), "passwords are case sensitive"
    assert key("user:Pass-1") != key("user:Pass1"), "a single dash is part of the value"
    # One pass over the line, as in the other SDKs: two single dashes around a
    # space stay two single dashes.
    assert key("a - -b") == "a--b"

    match = dispute_lines.match(
        ["a:b|c", "a b c", "x:y", "\xff", "q:w|e"], ["a:b|c", "q:w;e", "q|w:e"]
    )
    assert [row.status for row in match] == [
        "matched",
        "duplicate_line",
        "not_in_order",
        "not_in_order",
        "ambiguous",
    ]

    dispute_id = dispute_lines.dispute_id
    assert dispute_id("t-1", [LINE_A, LINE_B]) == dispute_id("t-1", [LINE_B, LINE_A])
    assert dispute_id("t-1", [LINE_A]) != dispute_id("t-1", [LINE_A, LINE_B])
    assert dispute_id("t-1", [LINE_A]) != dispute_id("t-2", [LINE_A])
    # UTF-8 byte order, not UTF-16 order: U+FF61 sorts before U+1F600.
    assert dispute_id("t", ["\U0001f600", "\uff61"]) == (
        "t:" + hashlib.sha256("\uff61\n\U0001f600".encode()).hexdigest()[:16]
    )

    preview = dispute_lines.preview
    assert preview("  a \n b\tc  ") == "a b c"
    # Exactly Python's str.split(), which Datamoll uses for the preview.
    assert preview("a\x1fb\x85c\u3000d") == "a b c d"
    assert preview("a\ufeffb\u200bc") == "a\ufeffb\u200bc"
    assert preview("ж" * 150) == "ж" * 139 + "...", "cut by characters, not bytes"
    assert preview("ж" * 140) == "ж" * 140


@pytest.mark.parametrize(
    ("line", "size"),
    [
        ("user:pass|mail@example.com", 29),
        ('a/b"c\\d\ne\tf\x01g\x7f', 31),
        ("Пароль:секрет|почта@пример.рф", 157),
        ("用户:密码|邮箱", 41),
        ("emoji\U0001f600:x|y", 24),
        ("\xa0\ufeff\u3000", 21),
    ],
)
def test_dispute_lines_cost_the_size_every_sdk_splits_requests_by(
    line: str, size: int
) -> None:
    # The same golden values are pinned in the PHP and Node SDKs.
    assert dispute_lines.request_cost(line) == size


def test_a_stored_preview_points_back_to_its_order_line() -> None:
    long = (
        "https://example.test/files/"
        + "k" * 130
        + "|+10000000000|https://example.test/code"
    )
    long_sibling = (
        "https://example.test/files/"
        + "k" * 130
        + "|+19999999999|https://example.test/code"
    )
    index = dispute_lines.index([LINE_A, LINE_B, long])
    lines_for = dispute_lines.lines_for_preview
    preview = dispute_lines.preview

    assert lines_for(preview(LINE_A), index) == [LINE_A]
    assert lines_for("bravo_user----Pass-B----b@example.test", index) == [
        LINE_B
    ], "a preview of the ---- form"
    assert lines_for(preview(long), index) == [long]
    assert lines_for(preview(long.replace("|", " | ")), index) == [
        long
    ], "cut preview of a spaced copy"
    assert lines_for("something:else", index) == []

    # Separators near the start: the buyer's spacing changes the cut preview itself.
    cookie = "login:password|" + "c" * 200
    spaced = preview("login : password | " + "c" * 200)
    assert spaced != preview(cookie)
    assert lines_for(spaced, dispute_lines.index([cookie, LINE_A])) == [cookie]
    assert lines_for("...", index) == []

    same_key = dispute_lines.index(["a:b|c", "a|b:c"])
    assert lines_for("a:b|c", same_key) == [
        "a:b|c"
    ], "the exact preview decides between lines with one key"
    assert len(lines_for("a b c", same_key)) == 2

    both = dispute_lines.index([long, long_sibling])
    assert (
        len(lines_for(preview(long), both)) == 2
    ), "a cut preview both lines share stays ambiguous"


@pytest.mark.asyncio
async def test_forward_dispute_sends_the_exact_order_lines_under_a_derived_repeatable_id() -> (
    None
):
    script = Scripted(
        [
            json_response(
                delivered_order([LINE_A, LINE_B, LINE_C]),
                headers={"x-request-id": "req_order"},
            ),
            json_response(
                dispute_for(501, [LINE_A, LINE_B]),
                status_code=201,
                headers={"x-request-id": "req_opened"},
            ),
        ]
    )

    result = await forward(
        script,
        {
            "ticket_id": "ticket-9",
            "external_order_id": "shop-70",
            "reason": " \u3000 Buyer cannot log in  ",
            "lines": [
                "bravo_user Pass-B | b@example.test",
                LINE_A,
                "someone:else",
                "   ",
                LINE_A,
            ],
        },
    )

    assert result.outcome == DatamollDisputeForwardResult.OPENED
    assert result.dispute_ids() == [501]
    assert result.is_forwarded()
    # Blank lines are dropped, the rest keep their order.
    assert statuses_of(result) == [
        FORWARDED,
        FORWARDED,
        DatamollDisputeForwardResult.LINE_NOT_IN_ORDER,
        DatamollDisputeForwardResult.LINE_DUPLICATE,
    ]
    assert [row.dispute_id for row in result.lines] == [501, 501, None, None]
    assert result.lines_with_status(FORWARDED) == [
        "bravo_user Pass-B | b@example.test",
        LINE_A,
    ]
    assert result.lines_with_status(DatamollDisputeForwardResult.LINE_NOT_IN_ORDER) == [
        "someone:else"
    ]
    assert result.request_ids == ["req_order", "req_opened"]
    assert result.order is not None
    assert result.order.order_id == 70

    lookup, create = script.requests
    assert (
        f"{lookup.method} {lookup.url}"
        == "GET https://example.test/api/v1/provider/orders/by-external-id/shop-70"
    )
    assert "idempotency-key" not in lookup.headers
    body = json.loads(create.content)
    expected_id = (
        "ticket-9:" + hashlib.sha256(f"{LINE_A}\n{LINE_B}".encode()).hexdigest()[:16]
    )
    # The order is named by the id just read; Unicode spaces in the reason are
    # trimmed like Datamoll trims them.
    assert body == {
        "order_id": 70,
        "external_dispute_id": expected_id,
        "reason": "Buyer cannot log in",
        "items": [LINE_A, LINE_B],
    }
    assert list(body) == ["order_id", "external_dispute_id", "reason", "items"]
    assert create.headers["idempotency-key"] == expected_id


@pytest.mark.asyncio
async def test_forward_dispute_by_order_id_reads_and_disputes_that_order() -> None:
    script = Scripted(
        [
            json_response(delivered_order([LINE_A, LINE_B])),
            json_response(dispute_for(503, [LINE_B]), status_code=201),
        ]
    )

    result = await forward(
        script, {"ticket_id": "t", "order_id": 70, "reason": "x", "lines": [LINE_B]}
    )

    assert result.outcome == DatamollDisputeForwardResult.OPENED
    assert (
        str(script.requests[0].url) == "https://example.test/api/v1/provider/orders/70"
    )
    assert json.loads(script.requests[1].content) == {
        "order_id": 70,
        "external_dispute_id": own_dispute_id("t", [LINE_B]),
        "reason": "x",
        "items": [LINE_B],
    }


@pytest.mark.asyncio
async def test_forward_dispute_trims_a_padded_external_order_id() -> None:
    script = Scripted(
        [
            json_response(delivered_order([LINE_A, LINE_B])),
            json_response(dispute_for(504, [LINE_A]), status_code=201),
        ]
    )

    result = await forward(
        script,
        {
            "ticket_id": "t",
            "external_order_id": "\xa0 shop-70\t\n",
            "reason": "x",
            "lines": [LINE_A],
        },
    )

    assert result.outcome == DatamollDisputeForwardResult.OPENED
    assert (
        str(script.requests[0].url)
        == "https://example.test/api/v1/provider/orders/by-external-id/shop-70"
    )
    assert json.loads(script.requests[1].content)["order_id"] == 70

    # A blank external id names no order, so order_id decides, as in Datamoll.
    script = Scripted(
        [
            json_response(delivered_order([LINE_A])),
            json_response(dispute_for(506, [LINE_A]), status_code=201),
        ]
    )
    await forward(
        script,
        {
            "ticket_id": "t",
            "external_order_id": " \u3000",
            "order_id": 70,
            "reason": "x",
            "lines": [LINE_A],
        },
    )
    assert (
        str(script.requests[0].url) == "https://example.test/api/v1/provider/orders/70"
    )
    body = json.loads(script.requests[1].content)
    assert body["order_id"] == 70
    assert "external_order_id" not in body

    # "\0" is not whitespace for Datamoll, so such a reason is kept as it is.
    script = Scripted(
        [
            json_response(delivered_order([LINE_A])),
            json_response(dispute_for(507, [LINE_A]), status_code=201),
        ]
    )
    await forward(
        script,
        {
            "ticket_id": "t",
            "external_order_id": "shop-70",
            "reason": "\0",
            "lines": [LINE_A],
        },
    )
    assert json.loads(script.requests[1].content)["reason"] == "\0"

    # The 255-character limit counts the trimmed id.
    longest = "x" * 255
    script = Scripted(
        [
            json_response(delivered_order([LINE_A])),
            json_response(dispute_for(505, [LINE_A]), status_code=201),
        ]
    )
    await forward(
        script,
        {
            "ticket_id": "t",
            "external_order_id": f"  {longest} ",
            "reason": "x",
            "lines": [LINE_A],
        },
    )
    assert str(script.requests[0].url).endswith(f"/orders/by-external-id/{longest}")
    assert len(script.requests) == 2


@pytest.mark.asyncio
async def test_forward_dispute_names_the_order_by_the_id_it_read() -> None:
    # Datamoll finds an order bought with only an Idempotency-Key by that key at
    # /orders/by-external-id, but POST /disputes matches external_order_id alone
    # and would answer 404.
    key_only = {**delivered_order([LINE_A]), "order_id": 95, "external_order_id": None}
    script = Scripted(
        [
            json_response(key_only),
            json_response(dispute_for(507, [LINE_A]), status_code=201),
        ]
    )

    result = await forward(
        script,
        {
            "ticket_id": "t",
            "external_order_id": "key-only-1",
            "reason": "x",
            "lines": [LINE_A],
        },
    )

    assert result.outcome == DatamollDisputeForwardResult.OPENED
    assert str(script.requests[0].url).endswith("/orders/by-external-id/key-only-1")
    assert json.loads(script.requests[1].content) == {
        "order_id": 95,
        "external_dispute_id": own_dispute_id("t", [LINE_A]),
        "reason": "x",
        "items": [LINE_A],
    }


@pytest.mark.asyncio
async def test_forward_dispute_validates_its_input_before_any_request() -> None:
    script = Scripted([json_response(delivered_order([LINE_A]))])
    async with scripted_client(script) as client:
        result = await client.forward_dispute(
            {
                "ticket_id": "t",
                "external_order_id": "shop-70",
                "reason": "x",
                "lines": ["not:ours"],
            }
        )
        assert result.outcome == DatamollDisputeForwardResult.NO_MATCHING_LINES
        assert script.methods == ["GET"], "foreign lines are never sent"

        for lines in ([], ["  ", "\n"]):
            with pytest.raises(
                ValueError, match="pass None to dispute the whole order"
            ):
                await client.forward_dispute(
                    {
                        "ticket_id": "t",
                        "external_order_id": "shop-70",
                        "reason": "x",
                        "lines": lines,
                    }
                )

        base: dict[str, object] = {
            "ticket_id": "t",
            "external_order_id": "shop-70",
            "reason": "x",
            "lines": None,
        }
        ticket_rule = "at most 200 visible ASCII characters"
        invalid: dict[str, tuple[dict[str, object], str]] = {
            # A misspelled `lines` must never become a whole-order dispute.
            "missing lines": (
                {"ticket_id": "t", "external_order_id": "shop-70", "reason": "x"},
                "lines is required: pass a list of lines, or None to dispute the whole order",
            ),
            "misspelled lines": (
                {
                    "ticket_id": "t",
                    "external_order_id": "shop-70",
                    "reason": "x",
                    "line": [LINE_A],
                },
                "Unknown forward_dispute keys: line.",
            ),
            "unknown keys next to lines": (
                {**base, "orderId": 70, "comment": "x"},
                "Unknown forward_dispute keys: comment, orderId.",
            ),
            "missing ticket": (
                {key: value for key, value in base.items() if key != "ticket_id"},
                "ticket_id must be a non-empty string",
            ),
            "both order refs": (
                {**base, "order_id": 70},
                "exactly one of external_order_id or order_id",
            ),
            "no order ref": (
                {"ticket_id": "t", "reason": "x", "lines": None},
                "exactly one of external_order_id or order_id",
            ),
            "long ticket": ({**base, "ticket_id": "t" * 201}, ticket_rule),
            "non-ASCII ticket": ({**base, "ticket_id": "工单-1"}, ticket_rule),
            "ticket with a line break": (
                {**base, "ticket_id": "t\r\nX-Injected: 1"},
                ticket_rule,
            ),
            "ticket with edge spaces": ({**base, "ticket_id": " t"}, ticket_rule),
            "blank reason": (
                {**base, "reason": " \u3000 "},
                "reason must be a non-empty string",
            ),
            "reason not UTF-8": (
                {**base, "reason": "\udcff"},
                "reason must be valid UTF-8 text",
            ),
            "slash id": (
                {**base, "external_order_id": " shop/70 "},
                'must not contain "/"',
            ),
            "blank id": (
                {**base, "external_order_id": " \t "},
                "exactly one of external_order_id or order_id",
            ),
            "id longer than 255 characters": (
                {**base, "external_order_id": " " + "x" * 256 + " "},
                "external_order_id must be at most 255 characters",
            ),
            "bool order id": (
                {"ticket_id": "t", "order_id": True, "reason": "x", "lines": None},
                "order_id must be a positive integer",
            ),
            "lines as one string": ({**base, "lines": LINE_A}, "lines must be a list"),
            "line not a string": ({**base, "lines": [1]}, "must be a string"),
            "too many lines": (
                {**base, "lines": ["a"] * 10_001},
                "at most 10000 entries",
            ),
        }
        for label, (request, message) in invalid.items():
            try:
                await client.forward_dispute(request)  # type: ignore[arg-type]
            except ValueError as error:
                assert message in str(error), f"{label}: {error}"
                continue
            pytest.fail(f"{label}: expected ValueError")

    assert len(script.requests) == 1

    long = Scripted(
        [
            json_response(delivered_order([LINE_A])),
            json_response(dispute_for(502, [LINE_A]), status_code=201),
        ]
    )
    await forward(
        long,
        {
            "ticket_id": "Ticket 7",
            "external_order_id": "shop-70",
            "reason": "我" * 5_003,
            "lines": [LINE_A],
        },
    )
    assert (
        json.loads(long.requests[1].content)["reason"] == "我" * 5_000
    ), "a long complaint is cut to 5000 characters, not refused"


@pytest.mark.asyncio
async def test_forward_dispute_names_the_other_dispute_that_already_holds_a_line() -> (
    None
):
    script = Scripted(
        [
            json_response(delivered_order([LINE_A, LINE_B, LINE_C])),
            dispute_error("duplicate_dispute_account", 409, {"count": 1}),
            dispute_list([dispute_for(900, [LINE_A], "pending", "bot-dispute-1")]),
            json_response(dispute_for(601, [LINE_B, LINE_C]), status_code=201),
        ]
    )

    result = await forward(
        script,
        {
            "ticket_id": "t",
            "external_order_id": "shop-70",
            "reason": "x",
            "lines": [LINE_C, LINE_B, LINE_A],
        },
    )

    assert result.outcome == DatamollDisputeForwardResult.OPENED
    assert result.dispute_ids() == [
        601
    ], "another ticket's dispute is not this ticket's"
    assert rows_of(result) == [
        (LINE_C, FORWARDED, 601),
        (LINE_B, FORWARDED, 601),
        (LINE_A, ALREADY_DISPUTED, 900),
    ]
    assert script.methods == ["GET", "POST", "GET", "POST"]
    assert (
        str(script.requests[2].url)
        == "https://example.test/api/v1/provider/disputes?page=1&size=100"
    )
    assert script.sent_dispute_items() == [[LINE_A, LINE_B, LINE_C], [LINE_B, LINE_C]]


@pytest.mark.asyncio
async def test_forwarding_the_same_ticket_again_finds_its_earlier_disputes() -> None:
    earlier = dispute_for(
        501, [LINE_A, LINE_B], "pending", own_dispute_id("t-5", [LINE_A, LINE_B])
    )

    superset = Scripted(
        [
            json_response(delivered_order([LINE_A, LINE_B, LINE_C])),
            dispute_error("duplicate_dispute_account", 409, {"count": 2}),
            dispute_list([earlier]),
            json_response(dispute_for(502, [LINE_C]), status_code=201),
        ]
    )
    result = await forward(
        superset,
        {
            "ticket_id": "t-5",
            "external_order_id": "shop-70",
            "reason": "x",
            "lines": [LINE_A, LINE_B, LINE_C],
        },
    )
    assert result.outcome == DatamollDisputeForwardResult.OPENED
    assert result.dispute_ids() == [501, 502]
    assert [row.dispute_id for row in result.lines] == [501, 501, 502]
    assert statuses_of(result) == [FORWARDED] * 3

    subset = Scripted(
        [
            json_response(delivered_order([LINE_A, LINE_B, LINE_C])),
            dispute_error("duplicate_dispute_account", 409, {"count": 1}),
            dispute_list([earlier]),
        ]
    )
    result = await forward(
        subset,
        {
            "ticket_id": "t-5",
            "external_order_id": "shop-70",
            "reason": "x",
            "lines": ["alpha_user Pass-A | a@example.test"],
        },
    )
    assert result.outcome == DatamollDisputeForwardResult.ALREADY_OPEN
    assert result.dispute_ids() == [501]
    assert result.is_forwarded()

    # Other tickets, even when one ticket id starts with another.
    for other, held in [
        ("t", earlier),
        ("t-5x", earlier),
        (
            "t-5",
            dispute_for(501, [LINE_A], "pending", own_dispute_id("t-5:9", [LINE_A])),
        ),
        ("t-5", dispute_for(501, [LINE_A], "pending", "t-5:manual")),
        # The whole external id must be this ticket's, not a part of it.
        ("5", dispute_for(501, [LINE_A], "pending", own_dispute_id("t-5", [LINE_A]))),
        (
            "t-5",
            dispute_for(
                501, [LINE_A], "pending", own_dispute_id("t-5", [LINE_A]) + "0"
            ),
        ),
    ]:
        foreign = Scripted(
            [
                json_response(delivered_order([LINE_A, LINE_B])),
                dispute_error("duplicate_dispute_account", 409, {"count": 1}),
                dispute_list([held]),
            ]
        )
        result = await forward(
            foreign,
            {
                "ticket_id": other,
                "external_order_id": "shop-70",
                "reason": "x",
                "lines": [LINE_A],
            },
        )
        label = f"{other} / {held['external_dispute_id']}"
        assert result.outcome == DatamollDisputeForwardResult.NOT_FORWARDED, label
        assert rows_of(result) == [(LINE_A, ALREADY_DISPUTED, 501)], label

    replay = Scripted(
        [
            json_response(delivered_order([LINE_A])),
            json_response({**dispute_for(701, [LINE_A]), "reused_existing": True}),
        ]
    )
    result = await forward(
        replay,
        {
            "ticket_id": "t",
            "external_order_id": "shop-70",
            "reason": "x",
            "lines": [LINE_A],
        },
    )
    assert result.outcome == DatamollDisputeForwardResult.ALREADY_OPEN
    assert replay.methods == ["GET", "POST"], "a replay needs no dispute list"


@pytest.mark.asyncio
async def test_forward_dispute_splits_a_refused_set_only_when_the_list_cannot_tell() -> (
    None
):
    script = Scripted(
        [
            json_response(delivered_order([LINE_A, LINE_B, LINE_C])),
            dispute_error("duplicate_dispute_account", 409, {"count": 1}),
            dispute_list([]),
            dispute_error("duplicate_dispute_account", 409, {"count": 1}),
            dispute_error("duplicate_dispute_account", 409, {"count": 1}),
            json_response(dispute_for(601, [LINE_B]), status_code=201),
            json_response(dispute_for(602, [LINE_C]), status_code=201),
        ]
    )

    result = await forward(
        script,
        {
            "ticket_id": "t",
            "external_order_id": "shop-70",
            "reason": "x",
            "lines": [LINE_C, LINE_B, LINE_A],
        },
    )

    assert result.outcome == DatamollDisputeForwardResult.OPENED
    assert [row.dispute_id for row in result.lines] == [602, 601, None]
    assert statuses_of(result) == [FORWARDED, FORWARDED, ALREADY_DISPUTED]
    assert script.sent_dispute_items() == [
        [LINE_A, LINE_B, LINE_C],
        [LINE_A, LINE_B],
        [LINE_A],
        [LINE_B],
        [LINE_C],
    ], "sorted halves, never the refused set again"

    whole = Scripted(
        [
            json_response(delivered_order([LINE_A, LINE_B, LINE_C])),
            dispute_error("account_already_refunded", 409, {"count": 3}),
            dispute_list([]),
        ]
    )
    result = await forward(
        whole,
        {
            "ticket_id": "t",
            "external_order_id": "shop-70",
            "reason": "x",
            "lines": None,
        },
    )
    assert result.outcome == DatamollDisputeForwardResult.NOT_FORWARDED
    assert statuses_of(result) == [ALREADY_REFUNDED] * 3
    assert whole.methods == [
        "GET",
        "POST",
        "GET",
    ], "a refusal covering every line is not split"

    foreign = Scripted(
        [
            json_response(delivered_order([LINE_A, LINE_B])),
            dispute_error(
                "account_not_found",
                422,
                {"requested_count": 2, "matched_count": 0, "unmatched_count": 2},
            ),
            dispute_list([]),
        ]
    )
    result = await forward(
        foreign,
        {
            "ticket_id": "t",
            "external_order_id": "shop-70",
            "reason": "x",
            "lines": None,
        },
    )
    assert statuses_of(result) == [NOT_ACCEPTED, NOT_ACCEPTED]
    assert foreign.methods == [
        "GET",
        "POST",
        "GET",
    ], "no line matched: nothing to split"

    mixed = Scripted(
        [
            json_response(delivered_order([LINE_A, LINE_B])),
            dispute_error("account_already_refunded", 409, {"count": 1}),
            dispute_list(
                [dispute_for(801, [LINE_A], "resolved", "bot-2", ["refunded"])]
            ),
            dispute_error(
                "account_not_found",
                422,
                {"requested_count": 1, "matched_count": 0, "unmatched_count": 1},
            ),
        ]
    )
    result = await forward(
        mixed,
        {
            "ticket_id": "t",
            "external_order_id": "shop-70",
            "reason": "x",
            "lines": None,
        },
    )
    assert result.outcome == DatamollDisputeForwardResult.NOT_FORWARDED
    assert rows_of(result) == [
        (LINE_A, ALREADY_REFUNDED, 801),
        (LINE_B, NOT_ACCEPTED, None),
    ]
    assert not result.is_forwarded()


@pytest.mark.asyncio
async def test_forward_dispute_keeps_each_request_under_datamolls_limits() -> None:
    lines = [f"user{i:04d}:pass|m{i:04d}@example.test" for i in range(1001)]
    ordered = sorted(lines)
    script = Scripted(
        [
            json_response(delivered_order(lines)),
            json_response(dispute_for(901, ordered[:1000]), status_code=201),
            json_response(dispute_for(902, ordered[1000:]), status_code=201),
        ]
    )
    result = await forward(
        script,
        {
            "ticket_id": "t",
            "external_order_id": "shop-70",
            "reason": "x",
            "lines": None,
        },
    )
    assert result.outcome == DatamollDisputeForwardResult.OPENED
    assert result.dispute_ids() == [901, 902]
    assert [len(items) for items in script.sent_dispute_items()] == [1000, 1]

    big = [f"user{i}:pass|" + chr(97 + i) * 60_000 for i in range(5)]
    script = Scripted(
        [
            json_response(delivered_order(big)),
            json_response(dispute_for(911, big[:3]), status_code=201),
            json_response(dispute_for(912, big[3:]), status_code=201),
        ]
    )
    await forward(
        script,
        {
            "ticket_id": "t",
            "external_order_id": "shop-70",
            "reason": "我" * 5_000,
            "lines": None,
        },
    )
    assert [len(items) for items in script.sent_dispute_items()] == [3, 2]
    for request in script.requests:
        assert (
            len(request.content) < 256 * 1024
        ), "every body fits nginx's 256 KiB limit"

    # A line costs its ASCII-escaped JSON length, as the PHP SDK counts it, so
    # sets and dispute ids match across SDKs and a body never outgrows the
    # limit whichever JSON form httpx sends.
    cyrillic = [chr(0x430 + i) * 10_000 for i in range(5)]
    script = Scripted(
        [
            json_response(delivered_order(cyrillic)),
            json_response(dispute_for(921, cyrillic[:3]), status_code=201),
            json_response(dispute_for(922, cyrillic[3:]), status_code=201),
        ]
    )
    await forward(
        script,
        {
            "ticket_id": "t",
            "external_order_id": "shop-70",
            "reason": "x",
            "lines": None,
        },
    )
    assert [len(items) for items in script.sent_dispute_items()] == [3, 2]


@pytest.mark.asyncio
async def test_forward_dispute_respects_the_24_hour_window_without_losing_earlier_forwards() -> (
    None
):
    created = ago(days=2)
    late = Scripted(
        [json_response(delivered_order([LINE_A], created)), dispute_list([])]
    )
    result = await forward(
        late,
        {
            "ticket_id": "t",
            "external_order_id": "shop-70",
            "reason": "x",
            "lines": [LINE_A],
        },
    )
    assert result.outcome == DatamollDisputeForwardResult.WINDOW_EXPIRED
    assert statuses_of(result) == [LINE_WINDOW_EXPIRED]
    assert result.deadline_at == utc_text(created + timedelta(days=1))
    assert late.methods == ["GET", "GET"], "nothing is sent after the window"

    # A retry after the window still finds what this ticket forwarded in time.
    done = Scripted(
        [
            json_response(delivered_order([LINE_A, LINE_B], ago(days=2))),
            dispute_list(
                [
                    dispute_for(
                        501,
                        [LINE_A],
                        "resolved",
                        own_dispute_id("t", [LINE_A]),
                        ["refunded"],
                        ago(hours=47),
                    )
                ]
            ),
        ]
    )
    result = await forward(
        done,
        {
            "ticket_id": "t",
            "external_order_id": "shop-70",
            "reason": "x",
            "lines": None,
        },
    )
    assert result.outcome == DatamollDisputeForwardResult.ALREADY_OPEN
    assert rows_of(result) == [
        (LINE_A, FORWARDED, 501),
        (LINE_B, LINE_WINDOW_EXPIRED, None),
    ]

    server = Scripted(
        [
            json_response(delivered_order([LINE_A], ago(hours=24, minutes=2))),
            dispute_error(
                "dispute_window_expired",
                409,
                {"deadline_at": "2026-09-29T10:00:00+00:00"},
            ),
            dispute_list([]),
        ]
    )
    result = await forward(
        server,
        {
            "ticket_id": "t",
            "external_order_id": "shop-70",
            "reason": "x",
            "lines": [LINE_A],
        },
    )
    assert result.outcome == DatamollDisputeForwardResult.WINDOW_EXPIRED
    assert result.deadline_at == "2026-09-29T10:00:00+00:00", "Datamoll's deadline wins"
    assert server.methods == [
        "GET",
        "POST",
        "GET",
    ], "inside the clock-skew margin Datamoll decides"


@needs_tzset
@pytest.mark.asyncio
async def test_dispute_times_are_utc_whatever_the_local_timezone() -> None:
    with local_timezone("Asia/Shanghai"):
        # Order 20 hours old: inside the window in UTC, past it if its time
        # were read as Shanghai time.
        recent = Scripted(
            [
                json_response(delivered_order([LINE_A], ago(hours=20))),
                json_response(dispute_for(1, [LINE_A]), status_code=201),
            ]
        )
        result = await forward(
            recent,
            {
                "ticket_id": "t",
                "external_order_id": "shop-70",
                "reason": "x",
                "lines": [LINE_A],
            },
        )
        assert result.outcome == DatamollDisputeForwardResult.OPENED

        # Disputes listed without a zone: the page of disputes opened after
        # the order must not look older than the order.
        newer = [
            dispute_for(
                dispute_id,
                [f"other:line{dispute_id}"],
                "pending",
                "x",
                None,
                ago(hours=1),
            )
            for dispute_id in range(400, 300, -1)
        ]
        paged = Scripted(
            [
                json_response(delivered_order([LINE_A, LINE_B], ago(hours=3))),
                dispute_error("duplicate_dispute_account", 409, {"count": 1}),
                dispute_list(newer, 150),
                dispute_list(
                    [
                        dispute_for(
                            300, [LINE_A], "pending", "bot-3", None, ago(hours=2)
                        )
                    ],
                    150,
                ),
                json_response(dispute_for(401, [LINE_B]), status_code=201),
            ]
        )
        result = await forward(
            paged,
            {
                "ticket_id": "t",
                "external_order_id": "shop-70",
                "reason": "x",
                "lines": None,
            },
        )
        assert rows_of(result) == [
            (LINE_A, ALREADY_DISPUTED, 300),
            (LINE_B, FORWARDED, 401),
        ]
        assert paged.methods == ["GET", "POST", "GET", "GET", "POST"]


@pytest.mark.asyncio
async def test_the_dispute_list_is_read_only_back_to_the_order() -> None:
    older = [
        dispute_for(
            dispute_id, [f"other:line{dispute_id}"], "pending", "x", None, ago(hours=5)
        )
        for dispute_id in range(200, 100, -1)
    ]
    script = Scripted(
        [
            json_response(delivered_order([LINE_A, LINE_B], ago(hours=1))),
            dispute_error("account_already_refunded", 409, {"count": 1}),
            dispute_list(older, 5000),
            dispute_error("account_already_refunded", 409, {"count": 1}),
            json_response(dispute_for(201, [LINE_B]), status_code=201),
        ]
    )
    result = await forward(
        script,
        {
            "ticket_id": "t",
            "external_order_id": "shop-70",
            "reason": "x",
            "lines": None,
        },
    )
    assert statuses_of(result) == [ALREADY_REFUNDED, FORWARDED]
    assert script.methods == [
        "GET",
        "POST",
        "GET",
        "POST",
        "POST",
    ], "one page of older disputes ends the search"


@pytest.mark.asyncio
async def test_forward_dispute_handles_orders_that_cannot_be_disputed() -> None:
    cases = {
        "unknown": (
            json_response(
                {
                    "error": {
                        "code": "order_not_found",
                        "message": "Order not found",
                        "details": None,
                    }
                },
                status_code=404,
            ),
            DatamollDisputeForwardResult.ORDER_NOT_FOUND,
        ),
        "processing": (
            processing_response({"status": "processing"}),
            DatamollDisputeForwardResult.ORDER_NOT_DELIVERED,
        ),
        "rejected": (
            terminal_operation_response("order_rejected", "product_unavailable"),
            DatamollDisputeForwardResult.ORDER_NOT_DELIVERED,
        ),
        "cancelled": (
            json_response(
                {
                    **delivered_order([]),
                    "status": "cancelled",
                    "payment_status": "refunded",
                    "items": [],
                }
            ),
            DatamollDisputeForwardResult.ORDER_NOT_DELIVERED,
        ),
        "refunded": (
            json_response({**delivered_order([LINE_A]), "payment_status": "refunded"}),
            DatamollDisputeForwardResult.ORDER_NOT_DELIVERED,
        ),
        "not fulfilled": (
            json_response({**delivered_order([LINE_A]), "status": "pending"}),
            DatamollDisputeForwardResult.ORDER_NOT_DELIVERED,
        ),
    }
    for label, (response, outcome) in cases.items():
        script = Scripted([response])
        result = await forward(
            script,
            {
                "ticket_id": "t",
                "external_order_id": "shop-70",
                "reason": "x",
                "lines": [LINE_A],
            },
        )
        assert result.outcome == outcome, label
        assert len(script.requests) == 1, label
        assert not result.is_forwarded(), label

    limited = Scripted(
        [
            json_response(delivered_order([LINE_A])),
            json_response(
                {"error": {"code": "429", "message": "Too many requests"}},
                status_code=429,
                headers={"retry-after": "5"},
            ),
        ]
    )
    with pytest.raises(DatamollApiError) as captured:
        await forward(
            limited,
            {
                "ticket_id": "t",
                "external_order_id": "shop-70",
                "reason": "x",
                "lines": [LINE_A],
            },
        )
    assert is_retryable_datamoll_error(
        captured.value
    ), "a rate-limited forward is retried later with the same arguments"
    assert get_datamoll_retry_after_seconds(captured.value) == 5.0

    invalid = Scripted(
        [
            json_response(delivered_order([LINE_A])),
            dispute_error("validation_error", 422),
        ]
    )
    with pytest.raises(DatamollApiError, match="validation_error"):
        await forward(
            invalid,
            {
                "ticket_id": "t",
                "external_order_id": "shop-70",
                "reason": "x",
                "lines": [LINE_A],
            },
        )


def dispute_page(disputes: list[tuple[int, str]], total: int) -> httpx.Response:
    return json_response(
        {
            "items": [
                {
                    **dispute_payload(dispute_id=dispute_id, status=status),
                    "items": [],
                }
                for dispute_id, status in disputes
            ],
            "total": total,
            "page": 1,
            "size": 100,
        }
    )


@pytest.mark.asyncio
async def test_refresh_disputes_pages_newest_first_and_stops_at_the_oldest_tracked_id() -> (
    None
):
    first = [(i, "resolved" if i == 250 else "pending") for i in range(300, 200, -1)]
    second = [(i, "rejected" if i == 150 else "pending") for i in range(200, 100, -1)]
    script = Scripted([dispute_page(first, 400), dispute_page(second, 400)])
    async with scripted_client(script) as client:
        result = await client.refresh_disputes([250, 150, 299, 150])

    assert list(result.final) == [250, 150]
    assert list(result.pending) == [299]
    assert result.missing == []
    assert [str(request.url) for request in script.requests] == [
        "https://example.test/api/v1/provider/disputes?page=1&size=100",
        "https://example.test/api/v1/provider/disputes?page=2&size=100",
    ]

    # 251 never existed: page 1 still reaches past it (ids can be out of
    # order within a second), page 2 is entirely older, so the scan ends.
    odd = [(i, "pending") for i in range(300, 100, -2)]
    older = [(i, "pending") for i in range(100, 0, -1)]
    gone = Scripted([dispute_page(odd, 1000), dispute_page(older, 1000)])
    async with scripted_client(gone) as client:
        result = await client.refresh_disputes([251], None, 5)
    assert result.missing == [251]
    assert len(gone.requests) == 2

    # Ids out of order at a page boundary: 250 is found on page 2 even though
    # page 1 already showed an older id.
    boundary = [row for row in first if row[0] != 250] + [(200, "pending")]
    next_page = [(250, "resolved")] + [row for row in second if row[0] != 200]
    assert len(boundary) == 100
    assert len(next_page) == 100
    skew = Scripted([dispute_page(boundary, 1000), dispute_page(next_page, 1000)])
    async with scripted_client(skew) as client:
        result = await client.refresh_disputes([250], None, 5)
    assert list(result.final) == [250]

    short = Scripted([dispute_page([(90, "pending")], 1000)])
    async with scripted_client(short) as client:
        result = await client.refresh_disputes([95], None, 5)
    assert result.missing == [95], "a short page is the end of the list"

    capped = Scripted([dispute_page(first, 400)])
    async with scripted_client(capped) as client:
        result = await client.refresh_disputes([150], None, 1)
    assert result.unchecked == [150], "stopped by max_pages, check again later"
    assert result.missing == []

    empty = Scripted()
    async with scripted_client(empty) as client:
        result = await client.refresh_disputes([])
        assert result.final == {}
        for invalid in ([0], [True], "150"):
            with pytest.raises(ValueError):
                await client.refresh_disputes(invalid)  # type: ignore[arg-type]
    assert empty.requests == []


def test_dispute_line_outcomes_map_decisions_back_to_the_partners_lines() -> None:
    long = (
        "https://example.test/files/"
        + "x" * 150
        + "|+10000000000|https://example.test/code"
    )
    dispute = dispute_for(
        801,
        [LINE_A, LINE_B, long],
        "resolved",
        None,
        ["refunded", "rejected", "refunded"],
    )

    outcomes = dispute_line_outcomes(
        dispute,  # type: ignore[arg-type]
        [
            "alpha_user Pass-A | a@example.test",
            LINE_B,
            long.replace("|", " | "),
            "unknown:line",
        ],
    )

    assert [row.status for row in outcomes] == [
        "refunded",
        "rejected",
        "refunded",
        "unknown",
    ]
    assert [row.refund_amount for row in outcomes] == ["1.00", "0.00", "1.00", "0.00"]
    assert outcomes[0].item_id == 80100
    assert len(dispute["items"][2]["submitted_preview"]) == 142, (  # type: ignore[index]
        "Datamoll keeps 139 characters and an ellipsis"
    )

    assert is_dispute_final(dispute)  # type: ignore[arg-type]
    assert not is_dispute_final({"status": "pending"})
    assert (
        dispute_id_from_transaction(
            {
                "type": "dispute_refund",
                "reference_id": "provider_dispute:501:partner_refund",
            }
        )
        == 501
    )
    assert (
        dispute_id_from_transaction(
            {"type": "purchase", "reference_id": "provider_purchase:7"}
        )
        is None
    )
    assert (
        dispute_id_from_transaction(
            {"type": "dispute_refund", "reference_id": "provider_dispute:x"}
        )
        is None
    )


PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 24
WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"\x00" * 16


def test_dispute_evidence_builds_a_screenshot_from_a_picture_file() -> None:
    import base64

    assert dispute_evidence(PNG) == {
        "content_type": "image/png",
        "data": base64.b64encode(PNG).decode(),
    }
    assert dispute_evidence(bytearray(JPEG))["content_type"] == "image/jpeg"
    assert dispute_evidence(memoryview(WEBP))["content_type"] == "image/webp"
    assert dispute_evidence(PNG + b"\x00" * (2 * 1024 * 1024 - len(PNG)))

    for refused in (
        b"",
        b"GIF89a" + b"\x00" * 20,
        PNG + b"\x00" * (2 * 1024 * 1024 - len(PNG) + 1),
        "iVBORw0KGgo=",
        None,
    ):
        with pytest.raises(ValueError):
            dispute_evidence(refused)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_create_dispute_sends_screenshots_and_keeps_their_counts() -> None:
    script = Scripted(
        [
            json_response(
                {**dispute_payload(), "evidence_count": 2, "reply_evidence_count": 0},
                status_code=201,
            )
        ]
    )
    screenshots = [
        dispute_evidence(PNG),
        {**dispute_evidence(JPEG), "content_type": "image/jpg"},
    ]

    async with scripted_client(script) as client:
        created = await client.create_dispute(
            {
                "external_order_id": "partner-order-1",
                "reason": "Banned at first login",
                "items": ["login:password"],
                "evidence": screenshots,
            }
        )

    assert json.loads(script.requests[0].content)["evidence"] == screenshots
    assert created.data["evidence_count"] == 2
    assert created.data["reply_evidence_count"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("validate_requests", [True, False])
async def test_create_dispute_refuses_screenshots_datamoll_would_refuse(
    validate_requests: bool,
) -> None:
    import base64

    good = dispute_evidence(PNG)
    encoded = good["data"]
    refused: list[object] = [
        [good] * 4,
        good,
        "not a list",
        [{"content_type": "image/png"}],
        [{**good, "name": "shot.png"}],
        [{**good, "content_type": "png"}],
        [{**good, "data": f"data:image/png;base64,{encoded}"}],
        [{**good, "data": encoded[:8] + "\n" + encoded[8:]}],
        [{**good, "data": encoded + "!"}],
        [{**good, "data": base64.b64encode(b"GIF89a" + b"\x00" * 10).decode()}],
        [{**good, "data": ""}],
        [{**good, "data": 123}],
    ]
    script = Scripted()
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(script))
    client = DatamollProviderClient(
        provider_key="key:secret",
        base_url="https://example.test/api/v1/provider",
        http_client=http_client,
        validate_requests=validate_requests,
    )
    try:
        for evidence in refused:
            with pytest.raises(ValueError):
                await client.create_dispute(
                    {  # type: ignore[typeddict-item]
                        "order_id": 7,
                        "reason": "Banned",
                        "evidence": evidence,
                    }
                )
    finally:
        await http_client.aclose()

    assert script.requests == []


@pytest.mark.asyncio
async def test_reads_dispute_screenshots_only_as_pictures() -> None:
    script = Scripted(
        [
            httpx.Response(
                200,
                content=PNG,
                headers={
                    "content-type": "image/png",
                    "content-disposition": 'attachment; filename="dispute-55-evidence1.png"',
                    "x-request-id": "req_shot",
                },
            ),
            httpx.Response(200, content=WEBP, headers={"content-type": "image/webp"}),
            json_response(
                {
                    "error": {
                        "code": "evidence_not_found",
                        "message": "Screenshot not found",
                        "details": None,
                    }
                },
                status_code=404,
            ),
            httpx.Response(
                200, content=b"<html></html>", headers={"content-type": "text/html"}
            ),
            httpx.Response(
                200, content=b"<svg/>", headers={"content-type": "image/png"}
            ),
        ]
    )

    async with scripted_client(script) as client:
        shot = await client.get_dispute_evidence(55, 1)
        reply = await client.get_dispute_reply_evidence(55, 3)
        with pytest.raises(DatamollApiError) as missing:
            await client.get_dispute_evidence(55, 2)
        for _ in range(2):
            with pytest.raises(DatamollApiError) as wrong:
                await client.get_dispute_evidence(55, 1)
            assert wrong.value.code == "invalid_response"
        for dispute_id, position in ((55, 0), (55, 4), (0, 1)):
            with pytest.raises(ValueError):
                await client.get_dispute_evidence(dispute_id, position)

    assert (shot.data.content_type, shot.data.content) == ("image/png", PNG)
    assert shot.request_id == "req_shot"
    assert (reply.data.content_type, reply.data.content) == ("image/webp", WEBP)
    assert missing.value.code == "evidence_not_found"
    assert missing.value.status_code == 404
    paths = [request.url.path for request in script.requests]
    assert paths[:3] == [
        "/api/v1/provider/disputes/55/evidence/1",
        "/api/v1/provider/disputes/55/reply-evidence/3",
        "/api/v1/provider/disputes/55/evidence/2",
    ]
    assert len(paths) == 5
    assert script.requests[0].headers["accept"].startswith("image/png")


@pytest.mark.asyncio
async def test_forward_dispute_attaches_screenshots_to_the_disputes_it_opens() -> None:
    screenshots = [dispute_evidence(PNG)]
    script = Scripted(
        [
            json_response(delivered_order([LINE_A, LINE_B])),
            json_response(dispute_for(501, [LINE_A, LINE_B]), status_code=201),
        ]
    )

    result = await forward(
        script,
        {
            "ticket_id": "ticket-9",
            "external_order_id": "shop-70",
            "reason": "Banned at first login",
            "lines": [LINE_A, LINE_B],
            "evidence": screenshots,
        },
    )

    assert result.outcome == DatamollDisputeForwardResult.OPENED
    body = json.loads(script.requests[1].content)
    assert body["evidence"] == screenshots
    assert list(body) == [
        "order_id",
        "external_dispute_id",
        "reason",
        "items",
        "evidence",
    ]

    # Without screenshots the request is the one earlier versions sent.
    plain = Scripted(
        [
            json_response(delivered_order([LINE_A])),
            json_response(dispute_for(502, [LINE_A]), status_code=201),
        ]
    )
    await forward(
        plain,
        {
            "ticket_id": "ticket-10",
            "external_order_id": "shop-70",
            "reason": "Banned",
            "lines": [LINE_A],
            "evidence": [],
        },
    )
    assert "evidence" not in json.loads(plain.requests[1].content)


@pytest.mark.asyncio
async def test_forward_dispute_checks_screenshots_first_and_never_hides_their_refusal() -> (
    None
):
    untouched = Scripted()
    with pytest.raises(ValueError):
        await forward(
            untouched,
            {
                "ticket_id": "ticket-9",
                "external_order_id": "shop-70",
                "reason": "Banned",
                "lines": [LINE_A],
                "evidence": [dispute_evidence(PNG)] * 4,
            },
        )
    assert untouched.requests == []

    # Screenshots switched off at Datamoll are not a refusal of the lines.
    script = Scripted(
        [
            json_response(delivered_order([LINE_A])),
            json_response(
                {
                    "error": {
                        "code": "evidence_unavailable",
                        "message": "Screenshots are not accepted now",
                        "details": None,
                    }
                },
                status_code=409,
            ),
        ]
    )
    with pytest.raises(DatamollApiError) as refused:
        await forward(
            script,
            {
                "ticket_id": "ticket-9",
                "external_order_id": "shop-70",
                "reason": "Banned",
                "lines": [LINE_A],
                "evidence": [dispute_evidence(PNG)],
            },
        )
    assert refused.value.code == "evidence_unavailable"
    assert len(script.requests) == 2
