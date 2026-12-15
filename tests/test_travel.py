"""Car hire from gari_me and short stays from Mahali Stays on Volt254."""

import pytest

from services import partner_listings as partners

SHOP = {"host": "volt254.co.ke", "x-forwarded-proto": "https"}

CAR = {
    "slug": "bmw-x3", "title": "BMW X3", "category": "SUV", "year": 2020, "transmission": "AUTOMATIC",
    "seats": 5, "dailyRateKes": 15000, "driverMode": "SELF_DRIVE", "locationCounty": "Nairobi",
    "locationTown": "Nairobi", "registrationPlate": "KDA 123A", "viewCount": 45,
    "platformCommissionPerDayKes": 900, "operatorId": "op-secret",
    "photos": [{"url": "https://storage.garime.co.ke/gari-me/hire/a.jpg"}],
    "operator": {"id": "op-secret", "businessName": "GariMe Rides", "verifiedAt": None},
}
STAY = {
    "id": 7, "slug": "3-bedroom-in-nyali", "code": "BLOCK 1", "title": "3 bedroom in nyali", "property_type": "apartment",
    "city": "Nyali", "neighbourhood": "Shanzu", "price_per_night": {"amount": 20000, "currency": "KES", "formatted": "KES 20,000"},
    "max_guests": 8, "bedrooms": 3, "bathrooms": 2, "latitude": -4.02, "longitude": 39.71,
    "cover": {"w480": "https://mahali.co.ke/rails/a-480.webp", "w800": "https://mahali.co.ke/rails/a-800.webp"},
    "rating": {"average": 4.83, "count": 6}, "url": "https://evil.example/x",
}


@pytest.fixture()
def partner(monkeypatch):
    calls = []
    answers = {}

    def fake(url, params, timeout=partners.WAIT_SECONDS):
        calls.append((url, dict(params)))
        for suffix, answer in answers.items():
            if url.endswith(suffix):
                return answer() if callable(answer) else answer
        return None

    partners.clear_cache()
    monkeypatch.setattr(partners, "fetch_json", fake)

    class Partner:
        pass

    Partner.calls = calls
    Partner.answers = answers
    yield Partner
    partners.clear_cache()


def cars_answer(*items):
    return {"items": list(items), "page": 1, "limit": 24, "total": len(items), "totalPages": 1}


def stays_answer(*items):
    return {"data": list(items), "meta": {"page": 1, "per_page": 24, "total": len(items), "pages": 1}}


def test_cars_link_to_garime_and_keep_internal_fields_out(env, partner):
    partner.answers["/car-hire/vehicles"] = cars_answer(CAR, {**CAR, "slug": "Bad Slug!"}, {**CAR, "slug": "free", "dailyRateKes": 0})
    body = env.client.get("/api/travel/car-hire").json()
    assert body["ok"] is True
    assert [car["slug"] for car in body["items"]] == ["bmw-x3"]
    car = body["items"][0]
    assert car["book_url"] == "https://garime.co.ke/hire/bmw-x3?utm_source=volt254&utm_medium=partner&utm_campaign=car-hire"
    assert car["daily_rate"] == "KES 15,000"
    assert car["photo"].startswith("https://garime.co.ke/_next/image?url=https%3A%2F%2Fstorage.garime.co.ke%2F")
    assert car["photo"].endswith("&w=640&q=75")
    text = str(body)
    for secret in ("KDA 123A", "op-secret", "900", "viewCount"):
        assert secret not in text


def test_a_car_with_an_out_of_town_rate_shows_both_prices(env, partner):
    partner.answers["/car-hire/vehicles"] = cars_answer(
        {**CAR, "slug": "rav4", "outOfCityDailyRateKes": 18500, "locationTown": "Westlands"},
        {**CAR, "slug": "same", "outOfCityDailyRateKes": 15000},
        {**CAR, "slug": "none", "outOfCityDailyRateKes": None},
        CAR,
    )
    items = {car["slug"]: car for car in env.client.get("/api/travel/car-hire").json()["items"]}
    rav4 = items["rav4"]
    assert rav4["daily_rate"] == "KES 15,000"
    assert rav4["out_of_town_rate_kes"] == 18500
    assert rav4["out_of_town_rate"] == "KES 18,500"
    assert rav4["hire_city"] == "Westlands"
    for slug in ("same", "none", "bmw-x3"):
        assert items[slug]["out_of_town_rate"] is None
        assert items[slug]["out_of_town_rate_kes"] is None
        assert items[slug]["hire_city"] is None
    page = env.client.get("/seo/html", headers={**SHOP, "x-original-uri": "/car-hire"}).text
    assert "KES 15,000 a day, or KES 18,500 a day if it leaves Westlands.</li>" in page
    assert page.count("if it leaves") == 1


def test_car_filters_are_whitelisted(env, partner):
    partner.answers["/car-hire/vehicles"] = cars_answer(CAR)
    env.client.get("/api/travel/car-hire", params={
        "q": "  bmw   x3 ", "county": "Mombasa", "category": "SUV", "driver": "WITH_DRIVER", "sort": "price_asc", "page": 2,
    })
    env.client.get("/api/travel/car-hire", params={"county": "Atlantis", "category": "TANK", "driver": "BOTH", "sort": "drop table"})
    first, second = partner.calls[0][1], partner.calls[1][1]
    assert first == {"page": 2, "limit": 24, "q": "bmw x3", "locationCounty": "Mombasa", "category": "SUV", "driverMode": "WITH_DRIVER", "sort": "price_asc"}
    assert second == {"page": 1, "limit": 24}


def test_answers_are_kept_and_the_last_good_one_shows_when_garime_is_down(env, partner, monkeypatch):
    partner.answers["/car-hire/vehicles"] = cars_answer(CAR)
    assert len(env.client.get("/api/travel/car-hire").json()["items"]) == 1
    env.client.get("/api/travel/car-hire")
    assert len(partner.calls) == 1  # second answer came from the cache
    partner.answers["/car-hire/vehicles"] = None
    monkeypatch.setattr(partners, "FRESH_SECONDS", 0)
    body = env.client.get("/api/travel/car-hire").json()
    assert body["ok"] is True and body["items"][0]["slug"] == "bmw-x3"
    assert len(partner.calls) == 2


def test_car_hire_says_so_when_garime_cannot_be_reached(env, partner):
    body = env.client.get("/api/travel/car-hire").json()
    assert body["ok"] is False
    assert body["items"] == []
    assert body["browse_url"] == "https://garime.co.ke/hire?utm_source=volt254&utm_medium=partner&utm_campaign=car-hire"


def test_stays_link_to_mahali_with_dates_and_drop_their_own_url(env, partner):
    partner.answers["/properties"] = stays_answer(STAY, {**STAY, "slug": "x", "price_per_night": None})
    partner.answers["/destinations"] = {"data": [{"name": "Nyali", "count": 30, "from": {"amount": 3500}}]}
    body = env.client.get("/api/travel/stays", params={"check_in": "2099-01-10", "check_out": "2099-01-12", "guests": 4, "type": "villa", "city": "Nyali"}).json()
    assert body["ok"] is True
    assert len(body["items"]) == 1
    stay = body["items"][0]
    assert stay["book_url"] == (
        "https://mahali.co.ke/properties/3-bedroom-in-nyali?utm_source=volt254&utm_medium=partner&utm_campaign=short-stays"
        "&check_in=2099-01-10&check_out=2099-01-12&guests=4"
    )
    assert stay["nightly"] == "KES 20,000"
    assert stay["photo"] == "https://mahali.co.ke/rails/a-800.webp"
    assert stay["rating"] == {"average": 4.8, "count": 6}
    assert "evil.example" not in str(body)
    assert body["options"]["destinations"] == [{"name": "Nyali", "count": 30, "from": "KES 3,500"}]
    params = [p for url, p in partner.calls if url.endswith("/properties")][0]
    assert params == {"page": 1, "per_page": 24, "city": "Nyali", "guests": 4, "property_type": "villa", "check_in": "2099-01-10", "check_out": "2099-01-12"}


def test_stay_filters_drop_bad_values(env, partner):
    partner.answers["/properties"] = stays_answer(STAY)
    env.client.get("/api/travel/stays", params={"city": "<script>", "type": "castle", "check_in": "2099-01-12", "check_out": "2099-01-10"})
    params = [p for url, p in partner.calls if url.endswith("/properties")][0]
    assert params == {"page": 1, "per_page": 24}


def test_crawler_pages_list_the_partner_listings(env, partner):
    partner.answers["/car-hire/vehicles"] = cars_answer(CAR)
    partner.answers["/properties"] = stays_answer({**STAY, "title": "Tom & <Jerry> villa"})
    cars = env.client.get("/seo/html", headers={**SHOP, "x-original-uri": "/car-hire"}).text
    assert "<h1>Car hire in Kenya</h1>" in cars
    assert "https://garime.co.ke/hire/bmw-x3?utm_source=volt254" in cars
    assert '<link rel="canonical" href="https://volt254.co.ke/car-hire">' in cars
    assert 'content="index, follow' in cars
    stays = env.client.get("/seo/html", headers={**SHOP, "x-original-uri": "/stays?city=Nyali"}).text
    assert "<h1>Short stays in Kenya</h1>" in stays
    assert "Tom &amp; &lt;Jerry&gt; villa" in stays
    assert 'content="noindex, follow"' in stays


def test_crawler_page_still_answers_when_partner_is_down(env, partner):
    page = env.client.get("/seo/html", headers={**SHOP, "x-original-uri": "/stays"})
    assert page.status_code == 200
    assert "not available right now" in page.text
    assert "https://mahali.co.ke/stays?utm_source=volt254" in page.text


def test_sitemap_and_robots_list_the_travel_pages(env, partner):
    sitemap = env.client.get("/seo/sitemap.xml", headers=SHOP).text
    assert "https://volt254.co.ke/car-hire</loc>" in sitemap
    assert "https://volt254.co.ke/stays</loc>" in sitemap
    robots = env.client.get("/seo/robots.txt", headers=SHOP).text
    assert "Allow: /car-hire" in robots and "Allow: /stays" in robots


def test_travel_preview_pictures_show_partner_photos(env, partner, monkeypatch):
    import io

    from PIL import Image

    from routers import seo

    def photo(url):
        buffer = io.BytesIO()
        Image.new("RGB", (640, 480), (180, 60, 40) if "garime" in url else (40, 120, 180)).save(buffer, format="JPEG")
        return buffer.getvalue()

    asked = []
    monkeypatch.setattr(seo, "_fetch", lambda url: asked.append(url) or photo(url))
    seo._previews.clear()
    partner.answers["/car-hire/vehicles"] = cars_answer(CAR, {**CAR, "slug": "vitz"})
    partner.answers["/properties"] = stays_answer(STAY)
    for path in ("/seo/og/car-hire.png", "/seo/og/stays.png"):
        response = env.client.get(path, headers=SHOP)
        assert response.status_code == 200 and response.headers["content-type"] == "image/png"
        picture = Image.open(io.BytesIO(response.content))
        assert picture.size == (1200, 630)
    assert any("garime.co.ke" in url for url in asked) and any("mahali.co.ke" in url for url in asked)
    page = env.client.get("/seo/html", headers={**SHOP, "x-original-uri": "/car-hire"}).text
    assert 'property="og:image" content="https://volt254.co.ke/og/car-hire.png"' in page
    assert 'og:image:width" content="1200"' in page


def test_travel_preview_pictures_draw_when_partner_is_down(env, partner, monkeypatch):
    from routers import seo

    monkeypatch.setattr(seo, "_fetch", lambda url: None)
    seo._previews.clear()
    for path in ("/seo/og/car-hire.png", "/seo/og/stays.png"):
        response = env.client.get(path, headers=SHOP)
        assert response.status_code == 200 and response.headers["content-type"] == "image/png"


def test_a_town_listed_twice_shows_once(env, partner):
    partner.answers["/properties"] = stays_answer(STAY)
    partner.answers["/destinations"] = {"data": [
        {"name": "Mombasa", "slug": "mombasa", "count": 78, "from": {"amount": 3000}},
        {"name": "Nyali", "slug": "nyali", "count": 2, "from": {"amount": 20000}},
        {"name": "Nyali", "slug": "nyali-", "count": 1, "from": {"amount": 15000}},
    ]}
    towns = env.client.get("/api/travel/stays").json()["options"]["destinations"]
    assert [(town["name"], town["count"]) for town in towns] == [("Mombasa", 78), ("Nyali", 3)]
    assert towns[1]["from"] == "KES 15,000"
