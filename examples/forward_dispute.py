import asyncio
import json
import os
import sys

from datamoll_provider import (
    DatamollApiError,
    DatamollProviderClient,
    get_datamoll_request_id,
    is_retryable_datamoll_error,
)

# Run when a buyer opens a dispute on your storefront. The ticket below stands
# in for your own ticket record and the sale it belongs to.
TICKET = {
    "id": "4512",
    "datamoll_external_order_id": os.environ.get(
        "DATAMOLL_EXTERNAL_ORDER_ID", "partner-order-8c1f"
    ),
    "message": "Two of the accounts ask for a phone number at login.",
    "lines": [
        "user1:pass1|mail1@example.com",
        "user2 pass2 | mail2@example.com",
    ],
}


async def main() -> int:
    async with DatamollProviderClient(
        api_key=os.environ["DATAMOLL_PROVIDER_API_KEY"],
        api_secret=os.environ["DATAMOLL_PROVIDER_API_SECRET"],
    ) as datamoll:
        try:
            result = await datamoll.forward_dispute(
                {
                    "ticket_id": f"ticket-{TICKET['id']}",
                    "external_order_id": TICKET["datamoll_external_order_id"],
                    "reason": TICKET["message"],
                    "lines": TICKET["lines"],
                }
            )
        except DatamollApiError as error:
            if is_retryable_datamoll_error(error):
                # Network, rate limit or server error: keep the ticket in a
                # retry queue and forward it again later with the same arguments.
                print(
                    f"retry later, request {get_datamoll_request_id(error)}",
                    file=sys.stderr,
                )
                return 75
            raise

    # Store per line: row.line, row.status, row.dispute_id.
    # Print statuses only: the lines themselves are credentials.
    print(
        json.dumps(
            {
                "outcome": result.outcome,
                "dispute_ids": result.dispute_ids(),
                "line_statuses": [row.status for row in result.lines],
                "deadline_at": result.deadline_at,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
