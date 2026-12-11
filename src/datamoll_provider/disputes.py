"""Helpers for applying Datamoll dispute decisions on the partner side."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from . import _dispute_lines
from .types import DatamollDisputeLineOutcome

# ASCII digits only: `\d` would also accept other scripts' digits.
_DISPUTE_REFUND_REFERENCE = re.compile(r"provider_dispute:([0-9]+):partner_refund")


def is_dispute_final(dispute: Mapping[str, Any]) -> bool:
    """True once Datamoll has decided the dispute.

    `resolved` (with refunded and possibly some rejected items) or `rejected`.
    """
    return isinstance(dispute, Mapping) and dispute.get("status") in (
        "resolved",
        "rejected",
    )


def dispute_line_outcomes(
    dispute: Mapping[str, Any], lines: Iterable[str]
) -> list[DatamollDisputeLineOutcome]:
    """What happened to each forwarded line in one dispute.

    Lines are matched through the `submitted_preview` Datamoll keeps for every
    item: exactly, or after the same spacing and separator tolerance
    forward_dispute() applies (the preview holds the delivered text, the
    partner may hold the buyer's copy of it).
    """
    if isinstance(lines, str):
        raise ValueError("lines must be a list of strings, not one string.")

    raw_items = dispute.get("items") if isinstance(dispute, Mapping) else None
    items = [
        item
        for item in (raw_items if isinstance(raw_items, list) else [])
        if isinstance(item, Mapping) and isinstance(item.get("submitted_preview"), str)
    ]

    outcomes: list[DatamollDisputeLineOutcome] = []
    for line in lines:
        if not isinstance(line, str):
            raise ValueError("Each dispute line must be a string.")
        candidates = _items_for_line(items, line)
        if len(candidates) != 1:
            outcomes.append(
                DatamollDisputeLineOutcome(
                    line=line, status="unknown", refund_amount="0.00", item_id=None
                )
            )
            continue

        item = candidates[0]
        status = item.get("status")
        status = status if isinstance(status, str) else "unknown"
        amount = item.get("partner_refund_amount")
        item_id = item.get("id")
        outcomes.append(
            DatamollDisputeLineOutcome(
                line=line,
                status=status,
                refund_amount=(
                    ("0.00" if amount is None else str(amount))
                    if status == "refunded"
                    else "0.00"
                ),
                item_id=item_id
                if isinstance(item_id, int) and not isinstance(item_id, bool)
                else None,
            )
        )

    return outcomes


def dispute_id_from_transaction(transaction: Mapping[str, Any]) -> int | None:
    """The dispute behind a `dispute_refund` balance transaction, or None."""
    if (
        not isinstance(transaction, Mapping)
        or transaction.get("type") != "dispute_refund"
    ):
        return None

    reference = transaction.get("reference_id")
    match = _DISPUTE_REFUND_REFERENCE.fullmatch(
        reference if isinstance(reference, str) else ""
    )
    if match is None:
        return None

    dispute_id = int(match.group(1))
    return dispute_id if dispute_id > 0 else None


def _items_for_line(
    items: list[Mapping[str, Any]], line: str
) -> list[Mapping[str, Any]]:
    line_preview = _dispute_lines.preview(line)
    exact = [item for item in items if item["submitted_preview"] == line_preview]
    if exact:
        return exact

    return [
        item
        for item in items
        if _dispute_lines.preview_matches(item["submitted_preview"], line)
    ]
