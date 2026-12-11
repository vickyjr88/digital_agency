"""Owner, Operations and Finance: who reaches what."""

import re

import pytest

import server
from auth.staff import AREAS, FINANCE, OPERATIONS, OWNER, areas_of
from database.models import User, UserRole
from test_security import app  # noqa: F401  (the whole API on a test database)


def area_routes():
    """Every route that names an area, as (method, path, area)."""
    found = []
    for route in server.app.routes:
        for dep in getattr(getattr(route, "dependant", None), "dependencies", []):
            area = getattr(dep.call, "area", None)
            if area:
                for method in route.methods - {"HEAD", "OPTIONS"}:
                    found.append((method, re.sub(r"\{[^}]+\}", "nothing-here", route.path), area))
    return found


@pytest.fixture()
def team(app):
    s = app.db()
    for name, role in (("ops", UserRole.OPERATIONS), ("money", UserRole.FINANCE)):
        s.add(User(id=name, email=f"{name}@example.test", password_hash="x", name=name, role=role))
    s.commit()
    s.close()
    return app


def test_no_admin_route_is_left_without_an_area():
    covered = {(m, p) for m, p, _ in area_routes()}
    for route in server.app.routes:
        path = re.sub(r"\{[^}]+\}", "nothing-here", getattr(route, "path", ""))
        if re.search(r"/admin(/|-|$)", path):
            for method in route.methods - {"HEAD", "OPTIONS"}:
                assert (method, path) in covered, f"{method} {route.path} has no area"
    assert len(covered) > 70


@pytest.mark.parametrize("who,role", [("boss", OWNER), ("ops", OPERATIONS), ("money", FINANCE), ("other", "user")])
def test_each_role_reaches_exactly_its_areas(team, who, role):
    team.login(who)
    wrong = []
    for method, path, area in area_routes():
        allowed = role in AREAS[area]
        if allowed and method != "GET":
            continue  # doing things is covered below; here we only need the door
        status = team.client.request(method, path).status_code
        if allowed and (status in (401, 403) or status >= 500):
            wrong.append(f"{role} should reach {method} {path} ({area}), got {status}")
        if not allowed and status != 403:
            wrong.append(f"{role} should be refused {method} {path} ({area}), got {status}")
    assert not wrong, "\n".join(wrong)


# The table in words, so a change to it has to be made on purpose.
@pytest.mark.parametrize("path,owner,operations,finance", [
    ("/api/admin/users", True, True, True),
    ("/api/orders/admin/all", True, True, True),
    ("/api/products/admin/all-products", True, True, False),
    ("/api/v2/disputes/admin/all", True, True, False),
    ("/api/tumanasi/admin/deliveries", True, True, False),
    ("/api/v2/admin/withdrawals/pending", True, False, True),
    ("/api/v2/wallet/admin/transactions", True, False, True),
    ("/api/admin/orders", True, False, True),
    ("/api/tumanasi/admin/rider-payments", True, False, True),
    ("/api/external", True, False, False),
])
def test_what_the_roles_mean(team, path, owner, operations, finance):
    for who, allowed in (("boss", owner), ("ops", operations), ("money", finance), ("other", False)):
        team.login(who)
        assert (team.client.get(path).status_code == 200) is allowed, (who, path)


@pytest.mark.parametrize("path", ["/api/admin/stats", "/api/v2/analytics/dashboard"])
def test_operations_sees_the_dashboard_without_the_money(team, path):
    team.login("ops")
    seen = team.client.get(path).json()
    assert not (seen["revenue"] or {}).get("total") and not seen.get("recent_transactions")
    assert "Wallets" not in seen.get("model_counts", {})
    team.login("money")
    assert team.client.get(path).json()["revenue"] is not None


def test_the_website_is_told_what_to_show(team):
    team.login("ops")
    me = team.client.get("/api/auth/me").json()
    assert me["role"] == "operations" and "money" not in me["areas"] and "catalogue" in me["areas"]
    team.login("other")
    assert team.client.get("/api/auth/me").json()["areas"] == []


def test_only_an_owner_changes_who_is_on_the_team(team):
    for who in ("ops", "money", "other"):
        team.login(who)
        assert team.client.put("/api/admin/users/other/role", json={"role": "admin"}).status_code == 403
    team.login("boss")
    assert team.client.put("/api/admin/users/boss/role", json={"role": "user"}).status_code == 400
    assert team.client.put("/api/admin/users/other/role", json={"role": "god"}).status_code == 400
    assert team.client.put("/api/admin/users/other/role", json={"role": "finance"}).status_code == 200
    assert "money" in areas_of(team.db().get(User, "other"))
    assert team.client.put("/api/admin/users/other/role", json={"role": "user"}).status_code == 200
    assert areas_of(team.db().get(User, "other")) == []


def test_removing_accounts(team):
    team.login("money")
    assert team.client.delete("/api/admin/users/faker").status_code == 403
    team.login("ops")
    for staff in ("boss", "money"):
        assert team.client.delete(f"/api/admin/users/{staff}").status_code == 403
    assert team.client.delete("/api/admin/users/ops").status_code == 400
    assert team.client.delete("/api/admin/users/faker").status_code == 200


@pytest.mark.parametrize("who", ["ops", "money"])
def test_staff_roles_do_not_become_owners_elsewhere(team, who):
    """Neither role edits access keys or promotes itself, whatever else it can do."""
    team.login(who)
    assert team.client.post("/api/external/register-app?name=Mine").status_code == 403
    assert team.client.put(f"/api/admin/users/{who}/role", json={"role": "admin"}).status_code == 403


def test_no_admin_reply_carries_a_password_hash(team):
    s = team.db()
    s.get(User, "other").password_hash = "SECRET-HASH-VALUE"
    s.commit()
    team.login("boss")
    paths = [p for m, p, _ in area_routes() if m == "GET"] + ["/api/auth/me", "/api/admin/users/other"]
    leaking = []
    for path in paths:
        text = team.client.get(path).text
        if "SECRET-HASH-VALUE" in text or "password_hash" in text:
            leaking.append(path)
    assert not leaking, leaking


def test_the_team_list_shows_staff_only(team):
    team.login("boss")
    listed = team.client.get("/api/admin/users", params={"role": "staff"}).json()
    assert sorted(u["id"] for u in listed["users"]) == ["boss", "money", "ops"]


def test_the_dashboard_counts_the_shop(team):
    team.login("boss")
    counts = team.client.get("/api/admin/stats").json()["model_counts"]
    assert counts["Products"] > 0 and counts["Brand Profiles"] > 0
