"""Visits and taps on the car hire and short stays pages are counted without saying who."""

from database.models import User, UserRole

PHONE = {"user-agent": "Mozilla/5.0 (iPhone)"}


def send(env, **action):
    return env.client.post("/api/events/travel", json=action, headers=PHONE)


def report(env, **params):
    session = env.db()
    if not session.get(User, "staff"):
        session.add(User(id="staff", email="staff@example.test", password_hash="x", name="Staff", role=UserRole.ADMIN))
        session.commit()
    session.close()
    env.login("staff")
    response = env.client.get("/api/admin/travel-analytics", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def section(found, key):
    return next(s for s in found["sections"] if s["key"] == key)


def test_visits_and_taps_out_are_counted_per_section_listing_and_day(env):
    for _ in range(3):
        assert send(env, section="car-hire", kind="visit").status_code == 204
    send(env, section="stays", kind="visit")
    send(env, section="car-hire", kind="open", item="toyota-prado-2019-abc", label="Toyota  Prado")
    send(env, section="car-hire", kind="open", item="toyota-prado-2019-abc", label="Toyota Prado")
    send(env, section="car-hire", kind="open", item="nissan-note-x1", label="Nissan Note")
    send(env, section="stays", kind="open", item="kilimani-loft", label="Kilimani loft")
    send(env, section="stays", kind="browse")
    send(env, section="stays", kind="open", item="a" * 151, label="A long name")  # the longest slug a partner may use

    found = report(env, days=7)
    cars, stays = section(found, "car-hire"), section(found, "stays")
    assert cars["partner"] == "gari_me" and stays["partner"] == "Mahali Stays"
    assert cars["totals"] == {"visit": 3, "open": 3, "browse": 0, "search": 0, "filter": 0}
    assert stays["totals"]["visit"] == 1 and stays["totals"]["open"] == 2 and stays["totals"]["browse"] == 1
    assert cars["top_listings"][0] == {"item": "toyota-prado-2019-abc", "name": "Toyota Prado", "opens": 2}
    assert {line["name"] for line in stays["top_listings"]} == {"Kilimani loft", "A long name"}
    assert len(found["daily"]) == 7
    assert found["daily"][-1] == {
        "date": found["range"]["to"], "car_hire_visit": 3, "car_hire_open": 3, "stays_visit": 1,
        "stays_open": 2, "car_hire_browse": 0, "stays_browse": 1,
    }
    assert found["counting_since"] and not found["comparable"]


def test_filters_are_kept_only_as_the_page_offers_them(env):
    send(env, section="car-hire", kind="filter", detail="county=Nairobi")
    send(env, section="car-hire", kind="filter", detail="county=Nairobi")
    send(env, section="car-hire", kind="filter", detail="category=SUV")
    send(env, section="car-hire", kind="filter", detail="county=Atlantis")  # not offered
    send(env, section="car-hire", kind="filter", detail="email=a@b.co")  # not a filter
    send(env, section="stays", kind="filter", detail="city=Diani")
    send(env, section="stays", kind="filter", detail="guests=4")
    send(env, section="stays", kind="filter", detail="check_in=2026-12-24")
    send(env, section="stays", kind="filter", detail="check_out=2026-12-27")
    send(env, section="stays", kind="filter", detail="guests=99")

    found = report(env)
    cars = section(found, "car-hire")
    assert cars["totals"]["filter"] == 3
    assert cars["filters"][0] == {"filter": "County: Nairobi", "count": 2}
    stays = section(found, "stays")
    assert {f["filter"]: f["count"] for f in stays["filters"]} == {"Where: Diani": 1, "Guests: 4": 1, "Dates picked": 1}


def test_searches_are_cleaned_and_keep_what_they_found(env):
    send(env, section="car-hire", kind="search", detail="  PRADO ", results=4)
    send(env, section="car-hire", kind="search", detail="call 0712 345 678", results=0)
    send(env, section="car-hire", kind="search", detail="x", results=0)
    searches = section(report(env), "car-hire")["searches"]
    assert searches == [{"term": "call", "count": 1, "results": 0}, {"term": "prado", "count": 1, "results": 4}]


def test_robots_bad_listings_and_unknown_sections_are_not_counted(env):
    env.client.post("/api/events/travel", json={"section": "stays", "kind": "visit"},
                    headers={"user-agent": "facebookexternalhit/1.1"})
    assert send(env, section="stays", kind="open", item="../../admin").status_code == 204
    assert send(env, section="stays", kind="open").status_code == 204
    assert send(env, section="flights", kind="visit").status_code == 422
    assert send(env, section="stays", kind="book").status_code == 422
    stays = section(report(env), "stays")
    assert stays["totals"] == {"visit": 0, "open": 0, "browse": 0, "search": 0, "filter": 0}


def test_the_report_is_for_staff_only(env):
    env.login("other")
    assert env.client.get("/api/admin/travel-analytics").status_code in (401, 403)
