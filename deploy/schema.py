"""Schema changes the running code needs. Safe to run again on every deploy."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text  # noqa: E402

from database import affiliate_models  # noqa: E402, F401  (social_posts points at products)
from database import store_slugs  # noqa: E402
from database import push_models  # noqa: E402
from database.config import engine  # noqa: E402
from database.models import Base  # noqa: E402
from database.social_models import IntegrationAudit, ShopIntegration, SocialPost, SocialSetting  # noqa: E402

# New tables, made here once so the two server processes do not race to create them at startup.
TABLES = [model.__table__ for model in (
    ShopIntegration, SocialSetting, SocialPost, IntegrationAudit, affiliate_models.ShopEvent,
    affiliate_models.TravelEvent, affiliate_models.SavedProduct, push_models.PushDevice, push_models.PushCampaign,
)]

STATEMENTS = [
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS channel VARCHAR(20)",
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS order_group VARCHAR(30)",
    "CREATE INDEX IF NOT EXISTS ix_orders_order_group ON orders (order_group)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS phone VARCHAR(20)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS delivery_area VARCHAR(200)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS onboarded_at TIMESTAMP",
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS customer_user_id VARCHAR(36)",
    "CREATE INDEX IF NOT EXISTS ix_orders_customer_user_id ON orders (customer_user_id)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified_at TIMESTAMP",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS email_code_hash VARCHAR(64)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS email_code_expires_at TIMESTAMP",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS email_code_sent_at TIMESTAMP",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS email_code_sends INTEGER",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS email_code_tries INTEGER",
    "ALTER TABLE brand_profiles ADD COLUMN IF NOT EXISTS slug VARCHAR(120)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS password_reset_hash VARCHAR(64)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS password_reset_expires_at TIMESTAMP",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS password_reset_sent_at TIMESTAMP",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS password_reset_sends INTEGER",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS password_reset_tries INTEGER",
]

with engine.begin() as connection:
    connection.execute(text("SET lock_timeout = '10s'"))
    for statement in STATEMENTS:
        connection.execute(text(statement))
    Base.metadata.create_all(connection, tables=TABLES)
    filled = store_slugs.fill(connection)
print(f"schema up to date ({len(STATEMENTS)} statements, {len(TABLES)} tables checked, {filled} store slugs filled)")
