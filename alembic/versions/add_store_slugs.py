"""store slugs: brand_profiles.slug for readable store addresses

Revision ID: store_slugs_001
Revises: shop_social_001
Create Date: 2026-12-15

Every store gets a slug from its brand name (drip-emporium). Two stores with the same name get
-2, -3 and so on, oldest first. The id addresses keep working: the shop redirects them to the slug.
"""
import sqlalchemy as sa
from alembic import op

from database.store_slugs import unique_slug

revision = "store_slugs_001"
down_revision = "shop_social_001"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("brand_profiles")}
    if "slug" not in columns:
        op.add_column("brand_profiles", sa.Column("slug", sa.String(120), nullable=True))

    rows = bind.execute(sa.text(
        "SELECT bp.id, b.name FROM brand_profiles bp LEFT JOIN brands b ON b.id = bp.brand_id "
        "WHERE bp.slug IS NULL OR bp.slug = '' ORDER BY bp.created_at, bp.id"
    )).fetchall()
    used = {row[0] for row in bind.execute(sa.text(
        "SELECT slug FROM brand_profiles WHERE slug IS NOT NULL AND slug <> ''"
    ))}
    for profile_id, name in rows:
        slug = unique_slug(lambda candidate: candidate in used, name)
        used.add(slug)
        bind.execute(sa.text("UPDATE brand_profiles SET slug = :slug WHERE id = :id"), {"slug": slug, "id": profile_id})

    indexes = {index["name"] for index in sa.inspect(bind).get_indexes("brand_profiles")}
    if "ix_brand_profiles_slug" not in indexes:
        op.create_index("ix_brand_profiles_slug", "brand_profiles", ["slug"], unique=True)


def downgrade():
    op.drop_index("ix_brand_profiles_slug", table_name="brand_profiles")
    op.drop_column("brand_profiles", "slug")
