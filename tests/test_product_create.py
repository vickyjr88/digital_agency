"""Adding a product from the seller's add-product page: what the page sends must be accepted."""

import database.affiliate_models as am

PAGE = {
    "brand_profile_id": "bp1",
    "name": "Running Sneakers",
    "description": "Light shoes for daily runs.",
    "category": "shoes",
    "call_to_order": False,
    "price": 3500,
    "commission_type": "percentage",
    "commission_rate": 10,
    "fixed_commission": None,
    "platform_fee_type": "percentage",
    "platform_fee_rate": 10,
    "platform_fee_fixed": None,
    "images": [],
    "thumbnail": None,
    "weight": None,
    "dimensions": None,
    "is_digital": False,
}


def created(env, r):
    assert r.status_code == 201, r.text
    return env.db().get(am.Product, r.json()["id"])


def test_typed_dimensions_are_stored_as_numbers(env):
    env.login("owner")
    r = env.client.post("/api/products/", json={**PAGE, "dimensions": "30 x 20 x 10"})
    assert created(env, r).dimensions == {"length": 30.0, "width": 20.0, "height": 10.0}


def test_dimensions_that_are_not_numbers_get_a_readable_refusal(env):
    env.login("owner")
    r = env.client.post("/api/products/", json={**PAGE, "dimensions": "big box"})
    assert r.status_code == 422
    assert "30 x 20 x 10" in r.json()["detail"][0]["msg"]


def test_a_fixed_platform_fee_needs_no_percentage(env):
    env.login("owner")
    r = env.client.post("/api/products/", json={
        **PAGE, "platform_fee_type": "fixed", "platform_fee_rate": None, "platform_fee_fixed": 50})
    product = created(env, r)
    fee_type = getattr(product.platform_fee_type, "value", product.platform_fee_type)
    assert (fee_type, float(product.platform_fee_fixed)) == ("fixed", 50.0)


def test_editing_accepts_typed_dimensions(env):
    env.login("owner")
    r = env.client.put("/api/products/priced", json={"dimensions": "40x30x15"})
    assert r.status_code == 200, r.text
    assert env.db().get(am.Product, "priced").dimensions == {"length": 40.0, "width": 30.0, "height": 15.0}
