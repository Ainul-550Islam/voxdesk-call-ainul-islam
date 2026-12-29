# File: app/db/call_link_models.py — a public call link (P11)
"""The public call link: one URL that lets a stranger talk to an agent.

A link is not a nice-looking alias for an agent id. It is a **spending
authorisation**: anyone who opens `https://<domain>/c/<slug>` can start a call
that costs the tenant money for every minute it runs. So the row carries its own
limits, and they are enforced before a call exists rather than watched
afterwards:

* ``max_call_seconds`` — the session TTL handed to the web-call token, checked
  again on the server at creation time;
* ``daily_minutes_cap`` — minutes per link per calendar day (tenant timezone),
  summed from the calls the link already started;
* ``enabled`` — the kill switch, and ``rotate`` mints a new slug so the old URL
  is dead even for people who kept it;
* one ``widget_key_id`` per link, so revoking the link revokes the credential the
  page uses to talk to the API. A link with no key cannot start a call.

``slug`` is generated from ``secrets`` and is the only public identifier: it is
not derived from the tenant, the agent, or a counter, because a guessable slug is
an open bar. The row also has no phone number in it — the caller never gives one,
which is the point of a browser call.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base

#: Bound the page's own controls and the API's validation with one set of numbers.
MIN_CALL_SECONDS = 30
MAX_CALL_SECONDS = 1800
DEFAULT_MAX_CALL_SECONDS = 600
MIN_DAILY_MINUTES = 1
MAX_DAILY_MINUTES = 600
DEFAULT_DAILY_MINUTES = 60

#: Page language. ``auto`` follows the browser and lets the agent answer in
#: either language, which is what a Dhaka caller with an English phone expects.
LANGUAGES = ("auto", "bn", "en")
DEFAULT_LANGUAGE = "auto"

#: Slug length: 12 url-safe characters from ``secrets.token_urlsafe`` is ~72 bits
#: of entropy, short enough to type from a poster, long enough not to be walked.
SLUG_BYTES = 9


def _uuid() -> uuid.UUID:
    return uuid.uuid4()


def _now() -> datetime:
    return datetime.now(timezone.utc)


class CallLink(Base):
    """One public call link, with the limits that make it safe to publish."""

    __tablename__ = "call_links"
    __table_args__ = (
        UniqueConstraint("slug", name="uq_call_links_slug"),
        Index("ix_call_links_tenant_id", "tenant_id"),
        Index("ix_call_links_tenant_enabled", "tenant_id", "enabled"),
        Index("ix_call_links_slug_enabled", "slug", "enabled"),
        Index("ix_call_links_agent", "tenant_id", "agent_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=_uuid)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    environment_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("environments.id", ondelete="SET NULL"), nullable=True
    )

    #: The agent this link talks to. Stored as the canonical public-key agent id
    #: (a UUID string), because that is what the widget-key boundary resolves.
    agent_id: Mapped[str] = mapped_column(String(120), nullable=False)
    #: The scoped credential the public page uses. Null means "not usable yet".
    widget_key_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("public_widget_keys.id", ondelete="SET NULL"), nullable=True
    )

    slug: Mapped[str] = mapped_column(String(32), nullable=False)
    label: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    language: Mapped[str] = mapped_column(String(8), nullable=False, default=DEFAULT_LANGUAGE)

    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    max_call_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=DEFAULT_MAX_CALL_SECONDS
    )
    daily_minutes_cap: Mapped[int] = mapped_column(
        Integer, nullable=False, default=DEFAULT_DAILY_MINUTES
    )
    #: Shown on the page before the caller taps Call. Off only where the tenant's
    #: own jurisdiction does not require it; the web-call path records regardless.
    recording_notice: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    rotation_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_by_email: Mapped[str] = mapped_column(String(255), nullable=False, default="")

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, onupdate=_now
    )
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_call_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    def is_live(self) -> bool:
        """Enabled *and* holding a credential: a keyless link cannot start a call."""
        return bool(self.enabled) and self.widget_key_id is not None

    def __repr__(self) -> str:  # never print the slug in a log line by accident
        return f"CallLink(id={self.id}, tenant_id={self.tenant_id}, enabled={self.enabled})"


__all__ = [
    "CallLink",
    "DEFAULT_DAILY_MINUTES",
    "DEFAULT_LANGUAGE",
    "DEFAULT_MAX_CALL_SECONDS",
    "LANGUAGES",
    "MAX_CALL_SECONDS",
    "MAX_DAILY_MINUTES",
    "MIN_CALL_SECONDS",
    "MIN_DAILY_MINUTES",
    "SLUG_BYTES",
]
