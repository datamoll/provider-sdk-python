import asyncio
import os

from datamoll_provider import DatamollProviderClient, PollOptions


async def upsert_local_product(product: dict) -> None:
    # Replace with partner DB write keyed by product["product_id"].
    print(
        {
            "product_id": product["product_id"],
            "stock": product["stock"],
            "price": product["price"],
            "updated_at": product["updated_at"],
        }
    )


async def main() -> None:
    async with DatamollProviderClient(
        api_key=os.environ["DATAMOLL_PROVIDER_API_KEY"],
        api_secret=os.environ["DATAMOLL_PROVIDER_API_SECRET"],
        default_language=os.environ.get("DATAMOLL_LANGUAGE", "en"),
    ) as datamoll:
        result = await datamoll.poll_catalog(
            {
                "updated_since": os.environ.get("LAST_SYNC_AT"),
                "limit": 100,
                "only_in_stock": True,
            },
            PollOptions(on_item=upsert_local_product),
        )

    print(
        {
            "pages": result.pages,
            "items": result.items,
            "last_request_id": result.last_request_id,
        }
    )


if __name__ == "__main__":
    asyncio.run(main())
