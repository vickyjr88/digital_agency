"""The real routers on a throwaway SQLite database."""

import os
import sys
import tempfile

DB = os.path.join(tempfile.mkdtemp(), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{DB}"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import database.affiliate_models as am  # noqa: E402
import database.config as cfg  # noqa: E402
import database.marketplace_models as mm  # noqa: E402
import database.social_models  # noqa: E402, F401  (registers the social tables)
import database.push_models  # noqa: E402, F401  (registers the push tables)
from auth.dependencies import get_current_user  # noqa: E402
from database.models import Base, Brand, User  # noqa: E402
from routers import affiliate, affiliate_analytics, brand_profiles, email_verification, feeds, password_reset, me, orders, products, push, saved, search, seo, shop_analytics, social_admin, travel, whatsapp_orders  # noqa: E402

engine = create_engine(f"sqlite:///{DB}", connect_args={"check_same_thread": False})
Session = sessionmaker(bind=engine)
METADATA = {Base.metadata, mm.Base.metadata, am.Base.metadata}


def seed():
    for metadata in METADATA:
        metadata.create_all(engine)
    s = Session()
    for uid, email in (("owner", "owner@example.test"), ("creator", "creator@example.test"),
                       ("other", "other@example.test")):
        s.add(User(id=uid, email=email, password_hash="x", name=uid))
    # One user, two stores.
    for number, brand in enumerate(("Store254", "Second Store"), 1):
        s.add(Brand(id=f"b{number}", user_id="owner", name=brand))
        s.add(am.BrandProfile(id=f"bp{number}", user_id="owner", brand_id=f"b{number}",
                              whatsapp_number=f"+25470000000{number}", business_location="Nairobi",
                              preferred_contact_method="whatsapp", is_active=True))
    rows = (("priced", "bp1", 15000, False), ("unpriced", "bp1", None, False),
            ("second", "bp2", 500, False), ("ebook", "bp1", 100, True))
    for pid, store, price, digital in rows:
        s.add(am.Product(id=pid, brand_profile_id=store, name=f"{pid} item", slug=pid,
                         description="A product for tests", category="Computers", price=price,
                         call_to_order=price is None, status="active", is_digital=digital,
                         commission_type="percentage", commission_rate=10, in_stock=True,
                         track_inventory=pid == "priced", stock_quantity=5 if pid == "priced" else None))
    s.add(mm.InfluencerProfile(id="inf", user_id="creator", display_name="Creator", niche="tech"))
    for pid in ("priced", "unpriced"):
        s.add(am.AffiliateLink(id=f"l-{pid}", influencer_id="inf", product_id=pid,
                               affiliate_code=f"C-{pid}", link_url="x", clicks=0, orders=0))
    s.commit()
    s.close()


@pytest.fixture()
def env():
    for metadata in METADATA:
        metadata.drop_all(engine)
    seed()
    app = FastAPI()
    for module in (me, saved, email_verification, password_reset, shop_analytics, search, products, affiliate, affiliate_analytics, brand_profiles, whatsapp_orders, orders, seo, social_admin, feeds, travel, push):
        app.include_router(module.router)

    def get_db():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[cfg.get_db] = get_db
    whatsapp_orders._recent.clear()
    password_reset._recent.clear()
    shop_analytics._recent.clear()
    push._recent.clear()

    class Env:
        client = TestClient(app)
        db = Session

        def login(self, user_id):
            app.dependency_overrides[get_current_user] = lambda: Session().get(User, user_id)

    return Env()
