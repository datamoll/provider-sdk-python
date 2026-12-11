# Datamoll Provider SDK for Python

Official async Python SDK for the Datamoll External Provider API.

This SDK is intended for partner backends, Telegram/aiogram bots, workers, and
automation services. Do not use it in browser/client-side code because provider
credentials are secrets.

## Status

`0.4.1` beta SDK. The public API surface maps to the current Datamoll
External OpenAPI contract and adds checkout-safe helpers:

- balance
- additive total, held, credit-limit, active-hold, and available balance fields
- categories
- catalog
- product details
- orders and order recovery
- polling helpers for catalog, orders, and balance transactions with adaptive
  rate-limit sleeps
- balance transactions
- disputes, including one-call forwarding of buyer disputes and refresh
  helpers for cron jobs
- OpenAPI-derived `TypedDict` request/response models
- Pydantic runtime validation for request/response contracts
- typed API errors with `X-Request-ID`

Changes between versions, including what `0.3.0` started to reject, are listed in
`CHANGELOG.md`.

## Install

```bash
pip install datamoll-provider-sdk
```

Requires Python 3.11 or newer. The package is published on PyPI as
[`datamoll-provider-sdk`](https://pypi.org/project/datamoll-provider-sdk/);
the import name is `datamoll_provider`.

Setups that already install from the Datamoll docs host keep working: every
version stays at `https://docs.datamollcore.com/downloads/` with a `.sha256`
file beside each archive, and the PEP 503 index at
`https://docs.datamollcore.com/simple/` keeps serving them. From `0.4.1` on, a
version there is the same file as on PyPI.

## Usage

```python
import os

from datamoll_provider import DatamollProviderClient


async with DatamollProviderClient(
    api_key=os.environ["DATAMOLL_PROVIDER_API_KEY"],
    api_secret=os.environ["DATAMOLL_PROVIDER_API_SECRET"],
    default_language="en",
    validate_requests=True,
    validate_responses=True,
) as datamoll:
    catalog = await datamoll.list_catalog({"language": "en"})

    order = await datamoll.create_order_with_recovery(
        {
            "product_id": 5,
            "quantity": 1,
            "external_order_id": "partner-order-10001",
        }
    )

print(
    {
        "order_id": order.data["order_id"],
        "status": order.data["status"],
        "request_id": order.request_id,
        "catalog_items": len(catalog.data["items"]),
    }
)
```

## Main Methods

Direct API wrappers:

- `get_balance()`
- `list_categories()`
- `list_catalog()`
- `get_product(product_id)`
- `create_order(data)`
- `get_order(order_id)`
- `get_order_by_external_id(external_order_id)`
- `get_order_by_idempotency(idempotency_key)`
- `list_orders(params)`
- `list_transactions(params)`
- `create_dispute(data)`
- `list_disputes(params)`
- `get_dispute(dispute_id)`
- `get_dispute_evidence(dispute_id, position)`
- `get_dispute_reply_evidence(dispute_id, position)`

Checkout-safe helpers:

- `create_order_with_recovery(data, options)`
- `wait_for_order(locator, options)`

Buyer dispute helpers:

- `forward_dispute(request, options)`
- `dispute_evidence(data)`
- `refresh_disputes(dispute_ids, options, max_pages)`
- `dispute_line_outcomes(dispute, lines)`
- `is_dispute_final(dispute)`
- `dispute_id_from_transaction(transaction)`

Polling helpers for cron/worker flows:

- `poll_catalog(params, options)`
- `poll_orders(params, options)`
- `poll_transactions(params, options)`

Error helpers:

- `is_datamoll_api_error(error)`
- `is_retryable_datamoll_error(error)`
- `get_datamoll_request_id(error)`
- `get_datamoll_retry_after_seconds(error)`

## Description Blocks and Order Archive

```python
catalog = await datamoll.list_catalog({"description": "product"})
product = catalog.data["items"][0]
product["description"], product["faq"], product["rules"], product["refund_policy"]
```

With `{"description": "product"}` the product's `description` holds only the
text about the product, and `faq`, `rules` and `refund_policy` carry the
description blocks without their headings (`None` when the product has none).
The default `"full"` answers as before, without the three keys.
`create_order()` and `create_order_with_recovery()` pass `archive` and
`archive_fallback`, and the order carries `archive_url` when Datamoll
assembled the archive (see the Datamoll External guide). Before `0.4.0` the
SDK validation dropped these keys.

## Runtime Validation

The SDK validates outgoing order/dispute payloads and successful API responses
against generated OpenAPI-derived models using Pydantic v2.

```python
try:
    balance = await datamoll.get_balance()
except DatamollApiError as error:
    if error.code == "invalid_response":
        report_to_support(error.request_id)
```

Validation is enabled by default. It can be disabled for emergency diagnostics
with `validate_requests=False` or `validate_responses=False`, but production
partner integrations should keep both enabled.

## Safe Checkout Pattern

Always create partner-side local orders first and pass their stable id as
`external_order_id`. Use letters, digits, `-`, `_`, `.` or `:`: an id with `/`
cannot be looked up again, and an id with leading or trailing spaces is
trimmed by Datamoll, so the SDK rejects both. Ids that differ only in letter
case are the same order for Datamoll.

```python
from datamoll_provider import DatamollApiError, is_retryable_datamoll_error

try:
    order = await datamoll.create_order_with_recovery(
        {
            "product_id": product.datamoll_product_id,
            "quantity": 1,
            "external_order_id": f"tg-order-{local_order.id}",
        }
    )
    await deliver_to_buyer(local_order.id, order.data["items"])
except DatamollApiError as error:
    if is_retryable_datamoll_error(error):
        # Not final: keep the order pending and call create_order_with_recovery()
        # again later (for example from a worker) with the same external_order_id.
        await mark_pending(local_order.id, error.code, error.request_id)
    else:
        # Final for this external_order_id; see the table below.
        await mark_failed(local_order.id, error.code, error.request_id)
```

`create_order_with_recovery()` returns only a delivered order
(`status=fulfilled`, `payment_status=paid`, with `items`). Along the way it:

- waits out HTTP `202 order_processing` and `503 order_processing_pending` by
  polling the same `external_order_id`, honoring `Retry-After`, for up to
  `processing_timeout` seconds (60 by default);
- after a timeout or network failure first looks the order up with
  `GET /orders/by-external-id/{external_order_id}`, and repeats the original
  `POST /orders` with the same payload and idempotency key only when Datamoll
  does not know the order;
- after `429` repeats the `POST` after `Retry-After`, without a lookup;
- caps every pause, including a long `Retry-After`, by the time left.

What an error means:

| Error | Final? | What to do |
| --- | --- | --- |
| `wait_timeout`, `order_processing` | No | The order is still being assembled, for example by a slow supplier. `details` holds the last status and the `requested_quantity` / `delivered_quantity` progress. Check again later with the same id. |
| `order_manual_review`, `order_result_unavailable` | No | A person has to look at the order. It may still complete or be rejected, possibly hours later. Check again later with the same id; contact Datamoll support with the request id if it stays there. |
| `timeout`, `network_error`, `429`, `5xx` (including `order_timeout` with `details.retry=same_idempotency_key`, `provider_busy`) | No | The result is unknown or the request was not processed. Retry later with the same id. |
| `order_timeout` with `details.retry=new_idempotency_key` | Yes | Datamoll stopped the purchase and will not charge it. This id is spent; buy again with a new id. |
| `order_rejected`, `order_failed` | Yes | The purchase failed after it was accepted; nothing was charged. `details["error_code"]` says why. |
| `insufficient_balance`, `out_of_stock`, `product_unavailable`, `product_not_found`, validation errors | Yes | Nothing was charged. The id stays rejected even after a top-up or restock: buy again with a new id, for example `tg-order-10001-2`. |
| `order_not_delivered` | Yes | Datamoll cancelled or refunded the order. Do not hand anything over. |
| `idempotency_mismatch` | Yes | Integration error: the id was already used with another product or quantity. Look the original order up before doing anything else. |

The lower-level methods do not interpret results: `create_order()` raises
`202` as a retryable `order_processing` error, and `get_order*()` /
`wait_for_order()` return a cancelled order as is. Do not rely on
`reused_existing`: an order recovered after a server-side timeout can come back
as `201` with `reused_existing=false`. Never recover by creating a new local
order id or idempotency key for an order that may still complete.

If an id keeps getting the same retryable answer for hours, contact Datamoll
support with the request id instead of retrying it forever.

In a bot handler or web request keep the whole wait short, for example
`CreateOrderWithRecoveryOptions(processing_timeout=20.0)`, and let a worker
finish pending orders: some supplier deliveries take minutes. Tune the wait
with `processing_timeout`, `processing_interval` and `processing_max_attempts`.

Do not log `order.data["items"]` in production logs. Delivered item lines are
customer secrets and should only be stored in the partner order-delivery path.

## Delegating Buyer Disputes

When a buyer opens a dispute on your storefront about goods you bought from
Datamoll, forward it with one call. Keep the `external_order_id` of the
Datamoll purchase on your sale record, and forward as soon as the buyer
complains: Datamoll accepts disputes for 24 hours after the order.

```python
result = await datamoll.forward_dispute(
    {
        "ticket_id": f"ticket-{ticket.id}",  # your id: visible ASCII, up to 200 characters
        "external_order_id": sale.datamoll_order_id,  # or "order_id": Datamoll's order id
        "reason": ticket.buyer_message,  # longer text is cut to 5000 characters
        "lines": ticket.disputed_lines,  # required; None disputes every line of the order
    }
)

for row in result.lines:
    await save_ticket_line(ticket.id, row.line, row.status, row.dispute_id)
```

What `forward_dispute()` takes care of:

- It reads the Datamoll order and sends only lines that belong to it, in the
  exact form Datamoll delivered them. The buyer's copy may differ in spaces,
  line breaks and field separators (`:`, `|`, `;`, `,`, tab, `----`); letter
  case must match, because passwords are case sensitive.
- `lines` is required: pass the buyer's lines, or `"lines": None` to dispute
  the whole order on purpose. Any other key is refused, so a misspelled
  `lines` can never open a whole-order dispute, and an empty line list, which
  Datamoll would read as the whole order, is never sent.
- A padded `external_order_id` is trimmed, as Datamoll trims the ids it
  stores, so the copy kept in your ticket finds the order.
- Lines that already have a Datamoll dispute or refund do not block the rest.
  They are reported, together with the dispute that holds them when Datamoll
  lists it.
- It is safe to repeat: one ticket never opens a second dispute for the same
  line. After a crash or a retryable error, call it again with the same
  arguments.
- A usual forward costs two requests. Orders of more than 1000 lines, or with
  very long lines, are sent in several requests, one dispute each.

`result.outcome` (also available as constants such as
`DatamollDisputeForwardResult.OPENED`):

| Outcome | Meaning |
|---|---|
| `opened` | At least one new Datamoll dispute; track `result.dispute_ids()`. |
| `already_open` | Nothing new: the lines already sit in disputes of this ticket, which `dispute_ids()` returns. |
| `not_forwarded` | Every matched line was refused: already disputed or refunded under another ticket, or not accepted. |
| `no_matching_lines` | No line belongs to this Datamoll order; nothing was sent. |
| `window_expired` | More than 24 hours passed since the order. Lines forwarded in time still show as `forwarded`. |
| `order_not_found` | Datamoll has no such order for your key. |
| `order_not_delivered` | The order is still processing, failed, or was cancelled and refunded. |

Line statuses: `forwarded`, `not_in_order`, `ambiguous` (the buyer's text fits
two delivered lines; send the exact line), `duplicate_line` (repeated in the
buyer's list), `already_disputed`, `already_refunded`, `not_accepted`,
`window_expired`. For `forwarded`, `already_disputed` and `already_refunded`,
`dispute_id` names the Datamoll dispute when it is known.
`result.lines_with_status(status)` returns the lines with one status,
`result.is_forwarded()` tells whether Datamoll holds a dispute for any of
them, and `result.deadline_at` is the end of the 24-hour window.

Invalid arguments raise `ValueError` before any request. Network errors, `429`
and `5xx` raise a `DatamollApiError` that `is_retryable_datamoll_error()`
accepts: queue the ticket and forward it again later with the same arguments.
See `examples/forward_dispute.py`.

### Screenshots

Up to 3 screenshots go with a dispute: PNG, JPEG or WebP, at most 2 MiB each.
Build each from the picture file's bytes with `dispute_evidence()` and pass
them as `evidence` to `forward_dispute()` or `create_dispute()`:

```python
from datamoll_provider import dispute_evidence

result = await datamoll.forward_dispute(
    {
        "ticket_id": f"ticket-{ticket.id}",
        "external_order_id": sale.datamoll_order_id,
        "reason": ticket.buyer_message,
        "lines": ticket.disputed_lines,
        "evidence": [dispute_evidence(data) for data in ticket.screenshot_files],
    }
)
```

- Screenshots are checked before any request: more than 3, an empty file, a
  file above 2 MiB or anything but PNG, JPEG or WebP raises `ValueError`.
  Datamoll also refuses a side above 10000 px (`422 evidence_invalid`).
- Every Datamoll dispute the call opens carries them, and each request with
  them counts toward Datamoll's 60 disputes with screenshots an hour. A
  dispute Datamoll already has keeps its pictures: forwarding again never adds
  or replaces them.
- `409 evidence_unavailable` means Datamoll does not take screenshots now:
  forward again without `evidence`. `503 evidence_busy` is retryable.
- `evidence_count` and `reply_evidence_count` of a dispute say how many
  pictures can be downloaded: yours with
  `get_dispute_evidence(dispute_id, position)`, the operator's (while the
  decision's reason is shown to you) with
  `get_dispute_reply_evidence(dispute_id, position)`. Both return a
  `DatamollDisputeEvidenceFile` with `content_type` and `content`; show it to
  buyers only as a picture, never as HTML. Datamoll deletes the pictures 90
  days after the decision.

### Applying Datamoll decisions

A cron job follows the tracked disputes and settles each line with the buyer:

```python
from datamoll_provider import dispute_line_outcomes

state = await datamoll.refresh_disputes(list(tracked_lines))  # dispute id -> lines
for dispute_id, dispute in state.final.items():
    for row in dispute_line_outcomes(dispute, tracked_lines[dispute_id]):
        if row.status == "refunded":
            await refund_buyer(dispute_id, row.line, row.refund_amount)
        elif row.status == "rejected":
            await explain_rejection(dispute_id, row.line, dispute.get("admin_reason"))
```

`refresh_disputes()` reads the dispute list newest first, about one request per
100 disputes opened since the oldest tracked one, and returns `final`
(`resolved` or `rejected`), `pending`, `missing` (not listed for your key) and
`unchecked` (not reached within `max_pages`; check again on the next run).

Datamoll credits each refund to your balance as a `dispute_refund`
transaction; `dispute_id_from_transaction(transaction)` returns its dispute id
for ledger reconciliation. The Datamoll order stays `fulfilled` and `paid`
after a partial refund. See `examples/sync_disputes.py`.

Dispute lines are credentials: keep them out of logs.

## Catalog Sync Pattern

For a cron/worker process, call polling helpers from the partner backend:

```python
async def upsert(product):
    await upsert_local_product(product)


async def checkpoint(state, page):
    await save_sync_checkpoint(
        {
            "last_request_id": state.last_request_id,
            "pages": state.pages,
            "items": state.items,
            "started_at": state.started_at,
            "finished_at": state.finished_at,
        }
    )


await datamoll.poll_catalog(
    {"updated_since": last_sync_at, "limit": 100, "language": "en"},
    PollOptions(
        respect_rate_limit=True,
        max_rate_limit_retries=3,
        on_item=upsert,
        on_checkpoint=checkpoint,
    ),
)
```

The SDK handles keyset pagination through `after_id`, retries `429` pages by
sleeping for `Retry-After`, and can pause before the next page when
`RateLimit-Remaining` reaches the configured threshold. The returned
`DatamollPollResult` includes page/item counters, rate-limit retry/sleep
counters, `last_request_id`, and `started_at` / `finished_at` timestamps for
local checkpoint storage. Datamoll API returns `Retry-After` on `429`; the SDK
60-second fallback is only for malformed intermediary/proxy responses.

`updated_since` is not a tombstone/delete feed. Use delta sync for frequent
updates, but also run a periodic full sync, for example every 6-24 hours, to
hide products that were disabled or removed from the partner catalog.
Use a 15-60 minute full sync interval only for small catalogs or stricter
stale-item removal requirements.

The scheduler, persistent sync state, distributed locks, and product table
mapping belong in the Starter Kit or partner backend because cron/systemd/
Docker/Kubernetes setup differs by project.

## Security Notes

- Keep `DATAMOLL_PROVIDER_API_KEY` and `DATAMOLL_PROVIDER_API_SECRET` only on a backend.
- The SDK rejects non-HTTPS `base_url` values unless `allow_insecure_http` is
  set for localhost development.
- Credentials, request IDs, idempotency keys, and timeouts are validated before
  any HTTP call so partner bugs fail locally with clear errors.
- Successful API responses are validated against generated models before they
  are returned to partner code.
- Extra request headers cannot override `X-Provider-Key`, `X-Request-ID`, or
  `User-Agent`.
- Values sent as HTTP headers must be ASCII: credentials, `user_agent`,
  `request_id`, custom header values and idempotency keys, including an
  `external_order_id` or `external_dispute_id` used as one. Anything else
  raises a `ValueError` that names the field before any request; ids that
  travel only in the URL or the JSON body may be any text.
- Polling has a `max_pages_per_cycle` guard, adaptive `Retry-After` handling,
  and `max_rate_limit_sleep` / `max_rate_limit_retries` caps so worker loops do
  not run unbounded on malformed pagination or rate-limit responses.
- Malformed paginated API responses become typed `DatamollApiError` exceptions
  with code `invalid_response` instead of generic Python errors.

## Local Development

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
python scripts/generate_models.py
python -m pytest
python -m compileall src
python -m build
```

The models follow the public Datamoll External OpenAPI contract
(https://docs.datamollcore.com/datamoll-external/openapi.yaml); the repository keeps a copy in
`openapi/datamoll-external.yaml`. `python scripts/generate_models.py` rebuilds
`src/datamoll_provider/models.py` from it, and CI fails when the committed
models differ from the contract.

Releases are published to PyPI from a `vX.Y.Z` tag by the `Release` workflow.

Release discipline is documented in `VERSIONING.md`; partner-visible changes
are recorded in `CHANGELOG.md`.
