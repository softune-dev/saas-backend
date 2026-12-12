"""Applying the store's delivery locations to every product."""


async def _store(account):
    # Signing up already creates the account's one store.
    listed = (await account.get("/sites")).json()
    site = (listed["items"] if isinstance(listed, dict) else listed)[0]
    made = await account.post(f"/sites/{site['id']}/products", json={"name": "Shirt", "price_cents": 100})
    assert made.status_code == 201, made.text
    return site, made.json()


async def test_saved_locations_reach_every_product(account):
    site, product = await _store(account)
    url = f"/sites/{site['id']}/shipping/apply-to-products"
    assert (await account.post(url)).status_code == 400  # nothing saved yet

    await account.patch(
        f"/sites/{site['id']}",
        json={"shipping": {"locations": [{"id": "1", "name": "Inside Dhaka", "charge_cents": 7000}]}},
    )
    assert (await account.post(url)).json() == {"updated": 1}

    after = (await account.get(f"/sites/{site['id']}/products/{product['id']}")).json()
    assert after["free_delivery"] is False
    assert after["delivery_charges"] == [{"name": "Inside Dhaka", "charge_cents": 7000}]


async def test_another_tenant_cannot_apply(two_accounts):
    a, b = two_accounts
    site, product = await _store(a)
    res = await b.post(f"/sites/{site['id']}/shipping/apply-to-products")
    assert res.status_code == 404
