"""Editing an existing product: renaming it, and images whose file names need encoding in a web address."""

from urllib.parse import quote, urlsplit

import database.affiliate_models as am
from core import minio_service
from routers import products

# How an image looked when a full, already-encoded address was stored instead of the object key.
KEY = "product-images/priced/20260223-b0e54937-Mockup_(4).png"
OLD_ADDRESS = f"https://storage.example.test/{minio_service.MINIO_BUCKET}/{quote(KEY)}?X-Amz-Signature=old"


def stored(env, **values):
    s = env.db()
    product = s.get(am.Product, "priced")
    for name, value in values.items():
        setattr(product, name, value)
    s.commit()
    s.close()


def read(env):
    return env.db().get(am.Product, "priced")


def test_renaming_a_product_saves_the_new_name(env):
    env.login("owner")
    r = env.client.put("/api/products/priced", json={"name": "A Better Title"})
    assert r.status_code == 200, r.text
    assert (read(env).name, read(env).slug) == ("A Better Title", "a-better-title")


def test_saving_without_renaming_keeps_the_shared_link(env):
    # The link may not match the title (it was set by hand or from an earlier title); an ordinary save must not move it.
    stored(env, slug="the-link-already-shared")
    env.login("owner")
    r = env.client.put("/api/products/priced", json={"name": "priced item", "price": 500})
    assert r.status_code == 200, r.text
    assert (read(env).slug, float(read(env).price)) == ("the-link-already-shared", 500.0)


def test_a_stored_address_is_not_encoded_twice(monkeypatch):
    # Signing happens locally and needs some key, which the test run does not have.
    monkeypatch.setattr(minio_service, "MINIO_ACCESS_KEY", "test")
    monkeypatch.setattr(minio_service, "MINIO_SECRET_KEY", "test")
    assert urlsplit(minio_service.sign_url(OLD_ADDRESS)).path == urlsplit(OLD_ADDRESS).path
    assert urlsplit(minio_service.sign_url(KEY)).path == urlsplit(OLD_ADDRESS).path


def test_removing_an_image_whose_name_needs_encoding(env, monkeypatch):
    removed = []
    monkeypatch.setattr(products, "delete_product_image", removed.append)
    env.login("owner")
    for entry in (KEY, OLD_ADDRESS):
        stored(env, images=[entry, "product-images/priced/other.png"], thumbnail=entry)
        # The edit screen takes the key out of the address it was shown, so it arrives encoded.
        r = env.client.delete("/api/products/priced/delete-image", params={"object_key": quote(KEY)})
        assert r.status_code == 200, r.text
        assert read(env).images == ["product-images/priced/other.png"]
        assert read(env).thumbnail == "product-images/priced/other.png"
    assert removed == [KEY, KEY]


def test_removing_an_image_the_product_does_not_have_touches_nothing(env, monkeypatch):
    removed = []
    monkeypatch.setattr(products, "delete_product_image", removed.append)
    stored(env, images=[KEY], thumbnail=KEY)
    env.login("owner")
    r = env.client.delete("/api/products/priced/delete-image", params={"object_key": "product-images/second/x.png"})
    assert r.status_code == 404
    assert removed == [] and read(env).images == [KEY]
