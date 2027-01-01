"""Phones that can get Volt254 push notifications, and the notifications the team writes.

A device is kept by its Firebase token. Signed in, it is linked to the account, so a
notification meant for one person (a test, or later an order update) reaches their phones.
Signed out, it stays for broadcasts to everyone with the app.
"""
from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, JSON, String
from sqlalchemy.sql import func

from database.models import Base, generate_uuid


class PushDevice(Base):
    __tablename__ = "push_devices"

    id = Column(Integer, primary_key=True, autoincrement=True)
    token = Column(String(1024), nullable=False, unique=True)
    platform = Column(String(10), nullable=False)  # android, ios or web
    app_version = Column(String(40))
    user_id = Column(String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    last_seen_at = Column(DateTime)
    disabled_at = Column(DateTime)  # Firebase said the token will never work again

    __table_args__ = (Index("ix_push_devices_user", "user_id"),)


class PushCampaign(Base):
    """A notification written in the admin. Draft, tested on the writer's phone, then sent once."""

    __tablename__ = "push_campaigns"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    title = Column(String(65), nullable=False)
    body = Column(String(240), nullable=False)
    link = Column(String(500))  # a site path like /shop/store/drip-emporium, or a full https address
    segment = Column(JSON, nullable=False)
    status = Column(String(10), nullable=False, default="draft")  # draft, sending, sent, failed
    created_by = Column(String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    test_sent_at = Column(DateTime)
    sent_at = Column(DateTime)
    recipient_count = Column(Integer)
    success_count = Column(Integer)
    failure_count = Column(Integer)
    last_error = Column(String(500))
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())
