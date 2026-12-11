import asyncio
import os

from datamoll_provider import DatamollProviderClient


async def main() -> None:
    async with DatamollProviderClient(
        api_key=os.environ["DATAMOLL_PROVIDER_API_KEY"],
        api_secret=os.environ["DATAMOLL_PROVIDER_API_SECRET"],
    ) as datamoll:
        order = await datamoll.create_order_with_recovery(
            {
                "product_id": int(os.environ["DATAMOLL_PRODUCT_ID"]),
                "quantity": 1,
                "external_order_id": os.environ["PARTNER_ORDER_ID"],
            }
        )

    # Do not log order.data["items"] in production; delivered lines are secrets.
    print(
        {
            "order_id": order.data["order_id"],
            "status": order.data["status"],
            "request_id": order.request_id,
            "reused_existing": order.data["reused_existing"],
        }
    )


if __name__ == "__main__":
    asyncio.run(main())
