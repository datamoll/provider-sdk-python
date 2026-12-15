# Changelog

All notable changes to the Datamoll Provider SDK for Python are documented in
this file.

This project follows Semantic Versioning. Before `1.0.0`, minor versions may
change beta APIs, but breaking changes must still be called out here.

## 0.4.2 - 2026-12-15

### Changed

- Published on PyPI by the GitHub `Release` workflow; the code is the same as
  `0.4.1`.

## 0.4.1 - 2026-12-11

### Changed

- Published on PyPI as `datamoll-provider-sdk`; the code is the same as
  `0.4.0`. The package now carries the MIT `LICENSE` and links to its source
  repository, issues and changelog.
- `0.4.0` stays on the Datamoll docs host unchanged; it is not on PyPI.

## 0.4.0 - 2026-12-10

### Added

- Dispute screenshots: `create_dispute()` and `forward_dispute()` take up to 3
  pictures in `evidence`, each built with `dispute_evidence(data)` from a PNG,
  JPEG or WebP file of at most 2 MiB and checked before any request;
  `forward_dispute()` sends them with every dispute it opens. Disputes carry
  `evidence_count` and `reply_evidence_count`, and
  `get_dispute_evidence()` / `get_dispute_reply_evidence()` download the
  partner's and the operator's pictures as `DatamollDisputeEvidenceFile`.
- `list_catalog()` and `get_product()` accept `{"description": "product"}` in
  their params: the product's `description` is then only the text about the
  product, and `ProviderProduct` carries `faq`, `rules` and `refund_policy`, the
  FAQ, rules and refund policy blocks of the description, each without its
  heading, or `None` when the product has none. The default `"full"` answers as
  before, without the three keys, so existing integrations see no change.
- The order archive: `ProviderOrderRequest` accepts `archive` and
  `archive_fallback`, `ProviderOrderResponse` carries `archive_url` and
  `ProviderProduct` carries `telegram_order_archive`.

### Fixed

- 0.3.0 validated payloads against models older than these fields and dropped
  what it did not know without an error: `archive: true` never reached
  Datamoll, so an ordinary order was bought instead of an archive, and
  `archive_url`, `telegram_order_archive` and the three description blocks were
  removed from answers. Screenshots met the same fate: `evidence` was dropped
  from `create_dispute()`, so the dispute opened without pictures. With 0.3.0 create the client with
  `validate_requests=False, validate_responses=False` to keep them.

## 0.3.0 - 2026-10-01

### Added

- Added `forward_dispute()`: one call forwards a buyer's dispute from the
  partner storefront to Datamoll. It sends only lines of the given order, in
  the exact delivered form (the buyer's copy may differ in spacing and field
  separators), isolates lines that already have a dispute or refund and names
  the dispute holding them, splits orders above 1000 lines or 192 KiB of lines
  into several requests, and is idempotent per ticket. It returns a
  `DatamollDisputeForwardResult` with one `DatamollDisputeForwardLine` per
  submitted line. `lines` is required (`None` disputes the whole order) and
  unknown keys are refused, so a misspelled `lines` can never open a
  whole-order dispute; a padded `external_order_id` is trimmed, as Datamoll
  trims the ids it stores. Lines are split into requests by the same
  measure every Datamoll SDK uses, so the dispute ids match across SDKs. The
  dispute request names the order by the `order_id` just read, so an order
  bought with only an `Idempotency-Key` can be disputed too.
- Added `refresh_disputes()` for cron jobs (`DatamollDisputeRefreshResult`)
  and the helpers `dispute_line_outcomes()`, `is_dispute_final()` and
  `dispute_id_from_transaction()` to apply Datamoll decisions per line and
  match `dispute_refund` transactions.

### Changed

These changes can reject input or results that 0.2.4 accepted.

- `create_order_with_recovery()` follows the server's real outcomes, checked
  against Core:
  - a lookup that finds the order still processing (HTTP 202 or a
    not-yet-final order) is waited out instead of being returned or retried
    as a new `POST`, and `503 order_processing_pending` is waited out like
    `202`;
  - `wait_timeout` is retryable and its `details` carry the last status code,
    error code, order status and `requested_quantity` /
    `delivered_quantity`; `wait_for_order()` raises the same error;
  - `order_manual_review` and `order_result_unavailable` are reported at once
    and are retryable: the order may still complete later;
  - `503 order_timeout` with `details.retry=new_idempotency_key` is final and
    no longer repeated with the same id;
  - a cancelled or refunded order is raised as `order_not_delivered` instead
    of being returned as a result;
  - every pause, including a long `Retry-After`, is capped by the time left,
    and a `429` answer to `POST` is retried without an order lookup.
- `external_order_id` values with `/` (Datamoll cannot look them up) or with
  leading/trailing whitespace (Datamoll trims them) are rejected before any
  request, and a dispute idempotency key longer than 255 bytes is rejected.
- `create_dispute()` now rejects before any request: both `order_id` and
  `external_order_id` (Datamoll used `order_id` and ignored the other) or
  neither, `items: []` (Datamoll disputes the whole order for it), a
  repeated line (Datamoll rejects the whole request) and a `reason` that is
  only whitespace, Unicode spaces included (Datamoll answers 422). Its
  limits follow Datamoll: `reason` up to 5000 characters and ids up to 255
  characters (were bytes), items up to 65536 bytes (was 10000).
- Values sent as HTTP headers must be ASCII without line breaks or other
  control characters, as httpx requires: an idempotency key (explicit, or
  taken from `external_order_id` / `external_dispute_id`), `request_id`,
  custom header values (also without leading or trailing spaces),
  credentials and `user_agent`. Anything else now raises a `ValueError`
  naming the field before any request, instead of httpx's
  `UnicodeEncodeError` or a retryable `network_error` that could be retried
  forever.
- `get_datamoll_retry_after_seconds()` reads an HTTP-date without a zone (the
  obsolete asctime form, or `-0000`) as GMT; before, it was read in the local
  timezone, so a server east of UTC did not wait at all and one west of UTC
  waited hours too long. Values that are not plain numbers of seconds, such
  as `inf` or `nan`, now fall back to the default delay. Numeric
  `Retry-After` values, which the Datamoll API sends, were not affected.
- Regenerated the OpenAPI-derived models from the current Datamoll External
  contract: the Telegram login-code request/response models and the optional
  `telegram_login_code` product field.

## 0.2.4 - 2026-08-04

### Changed

- Regenerated `ProviderBalanceResponse` for the additive `total_balance`,
  `held_balance`, `active_holds_count`, `credit_limit`, and
  `available_balance` fields while retaining the legacy `balance` field.
- Published a new patch artifact and checksum so the expanded generated model
  is never distributed under the older `0.2.3` package identity.

## 0.2.3 - 2026-07-10

### Changed

- `create_order_with_recovery()` now treats HTTP `202 order_processing` as an
  accepted order and polls the same `external_order_id` until the final order.
- Raw `create_order()` and lookup calls expose `202` as a retryable typed
  `DatamollApiError`, including `Retry-After` and `X-Request-ID`.
- Added bounded processing timeout, interval, and attempt options and made
  `wait_for_order()` honor `Retry-After` from processing responses.

## 0.2.2 - 2026-05-23

### Added

- Added adaptive polling guards for catalog, order, and transaction pollers:
  `429` pages are retried in-place using `Retry-After`, successful pages can
  pause before the next page when `RateLimit-Remaining` reaches the configured
  threshold, and callbacks can observe rate-limit sleeps and checkpoints.
- Expanded `DatamollPollResult` with started/finished timestamps, rate-limit
  retry/sleep counters, and completion reason for partner-side checkpoint
  storage.

### Changed

- Documented that `updated_since` is not a tombstone feed and partners should
  combine frequent delta sync with periodic full catalog sync.

## 0.2.1 - 2026-05-22

### Changed

- Tightened runtime validation for positive product/order/dispute IDs, lookup
  keys, default language, scalar query values, custom headers, order payload
  bounds, and dispute payload bounds.
- Added dispute create/list/get and duplicate-dispute regression coverage.

### Security

- Custom headers now reject invalid names and CR/LF values before transport,
  while protected Datamoll auth/correlation headers cannot be overridden.

## 0.2.0 - 2026-05-21

### Added

- Added runtime request validation for `create_order()` and `create_dispute()`
  payloads using OpenAPI-derived SDK models.
- Added runtime response validation for balance, categories, catalog, product,
  order, transaction, and dispute responses.
- Added typed `DatamollApiError(code="invalid_response")` failures when a
  successful API response does not match the public Provider API contract.
- Added `__version__` export.
- Added `VERSIONING.md` with the SDK release and compatibility policy.

### Changed

- Bumped the Python SDK package version from `0.1.0` to `0.2.0`.
- The default SDK `User-Agent` now includes `0.2.0`.
- Generated TypedDict models now use `typing_extensions.TypedDict` so Pydantic
  can validate them consistently on supported Python versions.

### Security

- Validation error details omit raw response input values, so malformed order
  responses do not expose delivered account lines through SDK exception details.

## 0.1.0 - 2026-05-21

### Added

- Initial async Python SDK for the Datamoll External Provider API.
- Balance, categories, catalog, product, orders, transactions, and disputes.
- Safe order recovery via `external_order_id`.
- `wait_for_order()` helper.
- Catalog/order/transaction polling helpers.
- Typed API errors with request-id and retry-after helpers.
- OpenAPI-derived `TypedDict` request/response models.
- Self-hosted wheel/sdist release packaging with SHA256 checksums.
