import asyncio
import os

from datamoll_provider import (
    DatamollProviderClient,
    dispute_id_from_transaction,
    dispute_line_outcomes,
)

# Cron job: applies Datamoll decisions to your tickets. TRACKED stands in for
# your storage: Datamoll dispute id -> the ticket lines forwarded into it.
TRACKED = {
    501: ["user1:pass1|mail1@example.com", "user2 pass2 | mail2@example.com"],
}


async def main() -> None:
    async with DatamollProviderClient(
        api_key=os.environ["DATAMOLL_PROVIDER_API_KEY"],
        api_secret=os.environ["DATAMOLL_PROVIDER_API_SECRET"],
    ) as datamoll:
        state = await datamoll.refresh_disputes(list(TRACKED))
        for dispute_id, dispute in state.final.items():
            outcomes = dispute_line_outcomes(dispute, TRACKED[dispute_id])
            for index, row in enumerate(outcomes):
                # "refunded": Datamoll credited refund_amount to your balance,
                # refund the buyer. "rejected": tell the buyer;
                # dispute["admin_reason"] explains the decision.
                print(
                    f"dispute {dispute_id} line {index}: {row.status} {row.refund_amount}"
                )
        print(
            f"pending: {len(state.pending)}, missing: {len(state.missing)}, "
            f"check later: {len(state.unchecked)}"
        )

        # Ledger: each refund arrives as a dispute_refund transaction.
        transactions = await datamoll.list_transactions(
            {"type": "dispute_refund", "limit": 50}
        )
        for transaction in transactions.data["items"]:
            print(
                f"transaction {transaction['id']}: "
                f"dispute {dispute_id_from_transaction(transaction)}, "
                f"{transaction['amount']}"
            )


if __name__ == "__main__":
    asyncio.run(main())
