"""add partner catalog keys to products

Revision ID: partner_catalog_external_ids
Revises: 5478e8a0d36b
Create Date: 2026-12-05

"""
from alembic import op


revision = "partner_catalog_external_ids"
down_revision = "5478e8a0d36b"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE products ADD COLUMN IF NOT EXISTS external_source VARCHAR(40)")
    op.execute("ALTER TABLE products ADD COLUMN IF NOT EXISTS external_id VARCHAR(120)")
    op.execute("ALTER TABLE products ADD COLUMN IF NOT EXISTS source_url VARCHAR(500)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_products_external_source ON products (external_source)")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_products_external_source_id "
        "ON products (external_source, external_id)"
    )
    op.execute(
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS call_to_order BOOLEAN NOT NULL DEFAULT FALSE"
    )
    op.execute("ALTER TABLE products ALTER COLUMN price DROP NOT NULL")


def downgrade():
    op.execute("DROP INDEX IF EXISTS uq_products_external_source_id")
    op.execute("DROP INDEX IF EXISTS ix_products_external_source")
    op.drop_column("products", "source_url")
    op.drop_column("products", "external_id")
    op.drop_column("products", "external_source")
