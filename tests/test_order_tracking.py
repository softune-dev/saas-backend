"""Storefront "Track order": by order number or phone, status only, one store."""

from tests.test_order_limit import _open_store, _order


async def _track(acct, query, host=None):
    return await acct.client.post(
        f"/public/site/{host or acct.subdomain}/orders/track", json={"query": query}
    )


async def test_track_by_number_and_by_phone(account_factory):
    acct = await account_factory("trial")
    product = await _open_store(acct)
    placed = (await _order(acct, product, phone="01711111111")).json()
    number = placed["order_number"]

    for query in (number, number.lower(), number.split("-")[1], "+880 1711-111111", "01711111111"):
        body = (await _track(acct, query)).json()
        assert [o["order_number"] for o in body["orders"]] == [number], query
        assert body["orders"][0]["stage"] == "placed"
        # Status only: nothing about who or what.
        assert set(body["orders"][0]) == {"order_number", "stage", "placed_at"}


async def test_unknown_number_and_other_store_find_nothing(account_factory):
    one = await account_factory("trial")
    two = await account_factory("trial")
    product = await _open_store(one)
    await _open_store(two)
    number = (await _order(one, product)).json()["order_number"]

    assert (await _track(one, "ORD-999999")).json() == {"orders": []}
    assert (await _track(one, "01799999999")).json() == {"orders": []}
    # The other store must not see this order, by number or by phone.
    assert (await _track(two, number)).json() == {"orders": []}
    assert (await _track(two, "01711111111")).json() == {"orders": []}
