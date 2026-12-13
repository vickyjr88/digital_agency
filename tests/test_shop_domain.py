from routers.orders import payment_return_base


def test_buyer_returns_to_the_shop_they_paid_from(monkeypatch):
    monkeypatch.setenv("FRONTEND_URL", "https://dexter.vitaldigitalmedia.net")
    assert payment_return_base("https://volt254.co.ke") == "https://volt254.co.ke"


def test_unknown_origin_is_not_used(monkeypatch):
    monkeypatch.setenv("FRONTEND_URL", "https://dexter.vitaldigitalmedia.net")
    for origin in (None, "https://evil.example", "https://volt254.co.ke.evil.example"):
        assert payment_return_base(origin) == "https://dexter.vitaldigitalmedia.net"
