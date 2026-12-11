from __future__ import annotations

import math
import re
from collections.abc import Mapping
from datetime import UTC
from email.utils import parsedate_to_datetime
from time import time
from typing import Any

# Codes after which the order may still complete (or was never sent):
# transport failures, rate limits, processing, manual review and a lookup that
# could not read a finished order.
_NOT_FINAL_CODES = frozenset(
    {
        "timeout",
        "network_error",
        "rate_limited",
        "order_processing",
        "order_processing_pending",
        "order_manual_review",
        "order_result_unavailable",
        "wait_timeout",
    }
)
# A plain decimal number of seconds; float() alone would also take "inf",
# "nan" and "1_000".
_RETRY_AFTER_SECONDS = re.compile(
    r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
)


class DatamollApiError(Exception):
    def __init__(
        self,
        *,
        status_code: int,
        code: str,
        message: str,
        request_id: str | None,
        retry_after: str | None = None,
        response_body: Any = None,
        details: Any = None,
        cause: BaseException | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.request_id = request_id
        self.retry_after = retry_after
        self.response_body = response_body
        self.details = details
        self.__cause__ = cause

    @property
    def status(self) -> int:
        return self.status_code

    @property
    def retryable(self) -> bool:
        return is_retryable_datamoll_error(self)


def is_datamoll_api_error(error: BaseException) -> bool:
    return isinstance(error, DatamollApiError)


def is_retryable_datamoll_error(error: BaseException) -> bool:
    if not isinstance(error, DatamollApiError):
        return False

    # "Will not be charged later": this identifier is spent, so repeating it can
    # never succeed. A new purchase needs a new external_order_id.
    if (
        error.code == "order_timeout"
        and _detail(error, "retry") == "new_idempotency_key"
    ):
        return False

    # The order is not final yet and may still complete, so checking again later
    # with the same identifier is the only safe move.
    return (
        error.code in _NOT_FINAL_CODES
        or error.status_code == 429
        or error.status_code >= 500
    )


def _detail(error: DatamollApiError, name: str) -> Any:
    return error.details.get(name) if isinstance(error.details, Mapping) else None


def get_datamoll_request_id(error: BaseException) -> str | None:
    if isinstance(error, DatamollApiError):
        return error.request_id
    return None


def get_datamoll_retry_after_seconds(
    error: BaseException, fallback: float = 0.0
) -> float:
    if not isinstance(error, DatamollApiError) or error.retry_after is None:
        return fallback

    retry_after = str(error.retry_after).strip()
    if not retry_after:
        return fallback

    if _RETRY_AFTER_SECONDS.fullmatch(retry_after):
        seconds = float(retry_after)
        return seconds if math.isfinite(seconds) and seconds >= 0 else fallback

    try:
        parsed = parsedate_to_datetime(retry_after)
    except (TypeError, ValueError, IndexError, OverflowError):
        return fallback

    # An HTTP-date is always GMT. The obsolete forms carry no zone (and "-0000"
    # means none), for which Python would otherwise assume local time.
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)

    return max(0.0, parsed.timestamp() - time())
