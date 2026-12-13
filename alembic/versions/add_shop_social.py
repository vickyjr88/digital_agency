"""shop connections, social posts, and the status kit

Revision ID: shop_social_001
Revises: partner_catalog_external_ids
Create Date: 2026-12-13

Secrets live in shop_integrations.secrets as one encrypted string.
The encryption key stays in SECRETS_ENCRYPTION_KEY and is not a column.
"""
from alembic import op


revision = "shop_social_001"
down_revision = "partner_catalog_external_ids"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS shop_integrations (
            id VARCHAR(36) PRIMARY KEY,
            provider VARCHAR(32) NOT NULL UNIQUE,
            enabled BOOLEAN NOT NULL DEFAULT FALSE,
            external_id VARCHAR(120),
            config JSON NOT NULL DEFAULT '{}'::json,
            secrets TEXT,
            token_expires_at TIMESTAMP,
            last_refresh_at TIMESTAMP,
            last_checked_at TIMESTAMP,
            last_error VARCHAR(500),
            updated_by VARCHAR(36),
            updated_at TIMESTAMP
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS social_settings (
            id VARCHAR(36) PRIMARY KEY,
            killed BOOLEAN NOT NULL DEFAULT FALSE,
            started BOOLEAN NOT NULL DEFAULT FALSE,
            facebook_enabled BOOLEAN NOT NULL DEFAULT FALSE,
            instagram_enabled BOOLEAN NOT NULL DEFAULT FALSE,
            threads_enabled BOOLEAN NOT NULL DEFAULT FALSE,
            x_enabled BOOLEAN NOT NULL DEFAULT FALSE,
            tiktok_enabled BOOLEAN NOT NULL DEFAULT FALSE,
            times JSON NOT NULL DEFAULT '["09:00", "13:00", "19:00"]'::json,
            cooldown_days INTEGER NOT NULL DEFAULT 30,
            photos_per_post INTEGER NOT NULL DEFAULT 5,
            status_count INTEGER NOT NULL DEFAULT 3,
            tiktok_mode VARCHAR(16) NOT NULL DEFAULT 'INBOX',
            whatsapp_number VARCHAR(32) NOT NULL DEFAULT '+254727206415',
            origin VARCHAR(200) NOT NULL DEFAULT 'https://volt254.co.ke',
            wordmark VARCHAR(40) NOT NULL DEFAULT 'Volt254',
            threads_token_error VARCHAR(240),
            tiktok_token_error VARCHAR(240),
            updated_at TIMESTAMP
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS social_posts (
            id VARCHAR(36) PRIMARY KEY,
            channel VARCHAR(20) NOT NULL,
            slot_key VARCHAR(80) NOT NULL,
            product_id VARCHAR(36) REFERENCES products(id) ON DELETE SET NULL,
            caption TEXT,
            image_url TEXT,
            status VARCHAR(20) NOT NULL DEFAULT 'pending',
            detail VARCHAR(500),
            attempts INTEGER NOT NULL DEFAULT 0,
            external_id VARCHAR(200),
            permalink TEXT,
            scheduled_for TIMESTAMP,
            posted_at TIMESTAMP,
            triggered_by VARCHAR(40),
            created_at TIMESTAMP,
            updated_at TIMESTAMP,
            CONSTRAINT uq_social_posts_channel_slot UNIQUE (channel, slot_key)
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_social_posts_channel_status ON social_posts (channel, status)")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS integration_audits (
            id VARCHAR(36) PRIMARY KEY,
            provider VARCHAR(32) NOT NULL,
            actor_id VARCHAR(36),
            action VARCHAR(40) NOT NULL,
            field_names JSON NOT NULL DEFAULT '[]'::json,
            created_at TIMESTAMP
        )
        """
    )


def downgrade():
    op.execute("DROP TABLE IF EXISTS integration_audits")
    op.execute("DROP TABLE IF EXISTS social_posts")
    op.execute("DROP TABLE IF EXISTS social_settings")
    op.execute("DROP TABLE IF EXISTS shop_integrations")
