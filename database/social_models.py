"""Shop connections and the social poster. One shop (Volt254) on this admin.

Secrets for a provider are one encrypted JSON string. Plain config (ids the
screen can show, caps, switches) stays in ordinary columns.
"""
from __future__ import annotations

from sqlalchemy import Column, DateTime, ForeignKey, Integer, JSON, String, Text, UniqueConstraint, Boolean
from sqlalchemy.sql import func

from database.models import Base, generate_uuid


class ShopIntegration(Base):
    __tablename__ = "shop_integrations"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    provider = Column(String(32), nullable=False, unique=True)
    enabled = Column(Boolean, nullable=False, default=False)
    external_id = Column(String(120))
    config = Column(JSON, nullable=False, default=lambda: {})
    secrets = Column(Text)
    token_expires_at = Column(DateTime)
    last_refresh_at = Column(DateTime)
    last_checked_at = Column(DateTime)
    last_error = Column(String(500))
    updated_by = Column(String(36))
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class SocialSetting(Base):
    """Singleton. Channels start off. `killed` stops every send, including Post now."""

    __tablename__ = "social_settings"

    id = Column(String(36), primary_key=True, default=lambda: "default")
    killed = Column(Boolean, nullable=False, default=False)
    started = Column(Boolean, nullable=False, default=False)
    facebook_enabled = Column(Boolean, nullable=False, default=False)
    instagram_enabled = Column(Boolean, nullable=False, default=False)
    threads_enabled = Column(Boolean, nullable=False, default=False)
    x_enabled = Column(Boolean, nullable=False, default=False)
    tiktok_enabled = Column(Boolean, nullable=False, default=False)
    times = Column(JSON, nullable=False, default=lambda: ["09:00", "13:00", "19:00"])
    cooldown_days = Column(Integer, nullable=False, default=30)
    photos_per_post = Column(Integer, nullable=False, default=5)
    status_count = Column(Integer, nullable=False, default=3)
    tiktok_mode = Column(String(16), nullable=False, default="INBOX")
    whatsapp_number = Column(String(32), nullable=False, default="+254727206415")
    origin = Column(String(200), nullable=False, default="https://volt254.co.ke")
    wordmark = Column(String(40), nullable=False, default="Volt254")
    threads_token_error = Column(String(240))
    tiktok_token_error = Column(String(240))
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class SocialPost(Base):
    __tablename__ = "social_posts"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    channel = Column(String(20), nullable=False)
    slot_key = Column(String(80), nullable=False)
    product_id = Column(String(36), ForeignKey("products.id", ondelete="SET NULL"))
    caption = Column(Text)
    image_url = Column(Text)
    status = Column(String(20), nullable=False, default="pending")
    detail = Column(String(500))
    attempts = Column(Integer, nullable=False, default=0)
    external_id = Column(String(200))
    permalink = Column(Text)
    scheduled_for = Column(DateTime)
    posted_at = Column(DateTime)
    triggered_by = Column(String(40))
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    __table_args__ = (UniqueConstraint("channel", "slot_key", name="uq_social_posts_channel_slot"),)


class IntegrationAudit(Base):
    """Field names and who changed them. Never the values."""

    __tablename__ = "integration_audits"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    provider = Column(String(32), nullable=False)
    actor_id = Column(String(36))
    action = Column(String(40), nullable=False)
    field_names = Column(JSON, nullable=False, default=lambda: [])
    created_at = Column(DateTime, server_default=func.now())
