"""Sales figures and creator requests cover every shop a seller owns, not only the first one."""

import database.affiliate_models as am


def _click(s, cid, product_id):
    link = s.query(am.AffiliateLink).filter_by(product_id=product_id).first()
    if link is None:
        link = am.AffiliateLink(id=f"l-{product_id}", influencer_id="inf", product_id=product_id,
                                affiliate_code=f"C-{product_id}", link_url="x", clicks=0, orders=0)
        s.add(link)
        s.flush()
    s.add(am.AffiliateClick(id=cid, affiliate_link_id=link.id, influencer_id="inf", product_id=product_id))


def _ask(s, aid, product_id):
    s.add(am.AffiliateApproval(id=aid, influencer_id="inf", product_id=product_id, status="pending",
                               application_message="I would like to promote this"))


def test_sales_figures_count_both_shops(env):
    s = env.db()
    _click(s, "c1", "priced")   # first shop
    _click(s, "c2", "second")   # second shop
    s.commit()
    env.login("owner")
    r = env.client.get("/api/affiliate-analytics/brand/dashboard?days=30")
    assert r.status_code == 200, r.text
    assert r.json()["total_products"] == 4
    assert r.json()["total_clicks"] == 2


def test_top_products_include_the_second_shop(env):
    env.login("owner")
    r = env.client.get("/api/affiliate-analytics/brand/top-products?limit=10")
    assert r.status_code == 200, r.text
    assert "second" in {p["product_id"] for p in r.json()}


def test_someone_without_a_shop_gets_empty_figures(env):
    env.login("other")
    r = env.client.get("/api/affiliate-analytics/brand/dashboard")
    assert r.status_code == 200, r.text
    assert r.json()["total_products"] == 0
    assert env.client.get("/api/affiliate-analytics/brand/top-products").json() == []


def test_creator_requests_from_both_shops_are_listed(env):
    s = env.db()
    _ask(s, "a1", "priced")
    _ask(s, "a2", "second")
    s.commit()
    env.login("owner")
    r = env.client.get("/api/affiliate/pending-approvals")
    assert r.status_code == 200, r.text
    assert {a["id"] for a in r.json()} == {"a1", "a2"}
    env.login("other")
    assert env.client.get("/api/affiliate/pending-approvals").json() == []


def test_a_request_on_the_second_shop_can_be_answered_only_by_its_owner(env):
    s = env.db()
    _ask(s, "a2", "second")
    s.commit()
    env.login("other")
    assert env.client.put("/api/affiliate/applications/a2/review", json={"status": "approved"}).status_code == 403
    env.login("owner")
    r = env.client.put("/api/affiliate/applications/a2/review", json={"status": "rejected", "rejection_reason": "Not now"})
    assert r.status_code == 200, r.text
    assert env.db().get(am.AffiliateApproval, "a2").status == "rejected"
