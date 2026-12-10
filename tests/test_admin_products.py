"""An admin manages any store's products; everyone else only their own."""

import database.affiliate_models as am
from database.models import User, UserRole
from routers import products


def add_admin(env):
    s = env.db()
    s.add(User(id="boss", email="boss@example.test", password_hash="x", name="boss", role=UserRole.ADMIN))
    s.commit()
    s.close()


def read(env, product_id="priced"):
    return env.db().get(am.Product, product_id)


def test_an_admin_edits_a_product_from_a_store_they_do_not_own(env):
    add_admin(env)
    env.login("boss")
    r = env.client.put("/api/products/priced", json={"price": 999, "description": "Edited by the team"})
    assert r.status_code == 200, r.text
    assert (float(read(env).price), read(env).description) == (999.0, "Edited by the team")


def test_an_admin_replaces_the_download_and_adds_a_picture(env, monkeypatch):
    add_admin(env)
    env.login("boss")
    monkeypatch.setattr(products, "upload_digital_product", lambda **k: {
        "object_key": "digital-products/ebook/new.pdf", "file_name": "new.pdf",
        "file_size": 3, "content_type": "application/pdf"})
    monkeypatch.setattr(products, "upload_product_image", lambda **k: {
        "object_key": "product-images/ebook/cover.png", "file_name": "cover.png",
        "file_size": 3, "content_type": "image/png"})
    monkeypatch.setattr(products, "delete_digital_product", lambda key: True)
    r = env.client.post("/api/products/ebook/upload-file", files={"file": ("new.pdf", b"abc", "application/pdf")})
    assert r.status_code == 200, r.text
    r = env.client.post("/api/products/ebook/upload-image", files={"file": ("cover.png", b"abc", "image/png")})
    assert r.status_code == 200, r.text
    assert (read(env, "ebook").digital_file_name, read(env, "ebook").images) == ("new.pdf", ["product-images/ebook/cover.png"])
    assert env.client.delete("/api/products/ebook/delete-file").status_code == 200
    assert read(env, "ebook").digital_file_key is None


def test_someone_else_still_cannot_touch_it(env):
    env.login("other")
    assert env.client.put("/api/products/priced", json={"price": 1}).status_code == 404
    assert env.client.delete("/api/products/priced").status_code == 404
    assert env.client.delete("/api/products/priced/delete-file").status_code == 404
    r = env.client.post("/api/products/priced/upload-image", files={"file": ("a.png", b"abc", "image/png")})
    assert r.status_code == 404
    assert (float(read(env).price), read(env).status) == (15000.0, "active")


def test_an_owner_can_edit_products_in_their_second_store(env):
    env.login("owner")
    r = env.client.put("/api/products/second", json={"price": 750})
    assert r.status_code == 200, r.text
    assert float(read(env, "second").price) == 750.0


def test_the_admin_list_filters_physical_and_digital(env):
    add_admin(env)
    env.login("boss")
    ids = lambda **params: sorted(p["id"] for p in env.client.get("/api/products/admin/all-products", params=params).json()["products"])
    assert ids() == ["ebook", "priced", "second", "unpriced"]
    assert ids(is_digital="true") == ["ebook"]
    assert ids(is_digital="false") == ["priced", "second", "unpriced"]


def test_removing_pictures_by_the_address_on_screen(env, monkeypatch):
    add_admin(env)
    env.login("boss")
    removed = []
    monkeypatch.setattr(products, "delete_product_image", removed.append)
    outside = "https://cdn.example.test/img/front.jpg"
    ours = "product-images/priced/our (1).png"
    s = env.db()
    s.get(am.Product, "priced").images = [outside, ours]
    s.get(am.Product, "priced").thumbnail = outside
    s.commit()
    s.close()
    shown = env.client.get("/api/products/priced").json()["images"]
    r = env.client.delete("/api/products/priced/delete-image", params={"object_key": shown[0]})
    assert r.status_code == 200, r.text
    assert (read(env).images, read(env).thumbnail, removed) == ([ours], ours, [])
    r = env.client.delete("/api/products/priced/delete-image", params={"object_key": shown[1]})
    assert r.status_code == 200, r.text
    assert (read(env).images, removed) == ([], [ours])
