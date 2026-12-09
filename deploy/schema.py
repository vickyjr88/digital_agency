"""Schema changes the running code needs. Safe to run again on every deploy."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text  # noqa: E402

from database.config import engine  # noqa: E402

STATEMENTS = [
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS channel VARCHAR(20)",
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS order_group VARCHAR(30)",
    "CREATE INDEX IF NOT EXISTS ix_orders_order_group ON orders (order_group)",
]

with engine.begin() as connection:
    connection.execute(text("SET lock_timeout = '10s'"))
    for statement in STATEMENTS:
        connection.execute(text(statement))
print(f"schema up to date ({len(STATEMENTS)} statements)")
