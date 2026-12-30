# File: app/alerts/notifier.py — deliver a fired alert to its channels
"""Alert delivery (PART 15, P15-04).

Delivery is separated from evaluation on purpose. The evaluation already
happened and is already stored; a SMTP timeout afterwards must not make the
metric look unevaluated. So this module *annotates* the event with what each
channel did, and downgrades the event to ``delivery_failed`` only when every
configured channel refused or errored.

Channel entries in ``alert_rules.channels`` accept two shapes::

    ["in_app", "webhook"]
    [{"channel": "webhook", "recipient": "https://ops.example/hook"}]

A bare channel name with no recipient is delivered only when the channel needs
none (``in_app``); otherwise the result is ``skipped_missing_recipient`` -- not
a silent success.

F17 adds the other entry point: :func:`raise_alert`, which creates an
``AlertEvent`` for something that was **not** produced by an ``alert_rules`` row.
The live path needed it. The auto-action engine already understands a ``keyword``
trigger and an ``alert`` action, but the route that runs it passes ``handlers={}``
— so every keyword alert was recorded as ``skipped: no_handler_registered``. The
handler below writes the event and delivers it, and it attaches no ``rule_id``
because the rule that fired lives in ``auto_action_rules``, a different table.
"""

from __future__ import annotations

import hashlib
import uuid
from typing import Any, Mapping, Sequence

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.alerts.evaluator import STATE_DELIVERY_FAILED, STATE_FIRED, AlertRuleView, describe
from app.core.logging import log
from app.db.monitoring_models import AlertEvent
from app.notifications.delivery import dispatch

#: Channels that need no recipient.
RECIPIENTLESS: frozenset[str] = frozenset({"in_app", "internal_alert"})

STATUS_ACCEPTED = "accepted"
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped_missing_recipient"


def parse_channels(channels: Sequence[Any] | None) -> list[tuple[str, str]]:
    """Normalise channel entries into ``(channel, recipient)`` pairs.

    Malformed entries are dropped rather than guessed at; the route validates
    them on write, so anything malformed here was written by an older client.
    """
    pairs: list[tuple[str, str]] = []
    for entry in channels or ():
        if isinstance(entry, str):
            name = entry.strip().lower()
            if name:
                pairs.append((name, ""))
            continue
        if isinstance(entry, Mapping):
            name = str(entry.get("channel") or entry.get("name") or "").strip().lower()
            recipient = str(entry.get("recipient") or entry.get("target") or "").strip()
            if name:
                pairs.append((name, recipient))
    return pairs


def build_body(event: AlertEvent, rule: AlertRuleView) -> str:
    """The message text. Contains the metric and the rule, never call content."""
    observed = event.observed_value
    return (
        f"[VoxDesk alert] {rule.name}\n"
        f"{describe(rule)}\n"
        f"observed: {observed:g} at threshold {rule.comparator} {rule.threshold:g}\n"
        f"rule: {rule.id}  event: {event.id}"
    )


async def deliver(
    session: AsyncSession,
    event: AlertEvent,
    rule: AlertRuleView,
    *,
    adapters: dict | None = None,
) -> list[dict[str, Any]]:
    """Send one event to every configured channel and record what happened."""
    body = build_body(event, rule)
    deliveries: list[dict[str, Any]] = []
    configured = 0
    successful = 0

    for channel, recipient in parse_channels(rule.channels):
        if channel in RECIPIENTLESS and not recipient:
            # The stored event *is* the in-app notification.
            deliveries.append(
                {"channel": channel, "status": STATUS_ACCEPTED, "recipient": "", "detail": "stored"}
            )
            configured += 1
            successful += 1
            continue
        if not recipient:
            deliveries.append(
                {
                    "channel": channel,
                    "status": STATUS_SKIPPED,
                    "recipient": "",
                    "detail": "no recipient configured",
                }
            )
            continue

        configured += 1
        try:
            result = await dispatch(channel, recipient=recipient, body=body, adapters=adapters)
        except Exception as exc:  # a transport crash is a delivery failure, not a crash
            log.warning(
                "alerts.delivery_failed",
                event_id=str(event.id),
                channel=channel,
                error_type=type(exc).__name__,
            )
            deliveries.append(
                {
                    "channel": channel,
                    "status": STATUS_FAILED,
                    "recipient": _mask(recipient),
                    "detail": f"{type(exc).__name__}",
                }
            )
            continue

        outcome = str(getattr(result, "outcome", "") or "")
        category = str(getattr(result, "category", "") or "")
        if outcome == STATUS_ACCEPTED:
            successful += 1
        deliveries.append(
            {
                "channel": channel,
                "status": outcome or STATUS_FAILED,
                "recipient": _mask(recipient),
                "detail": category,
            }
        )

    event.deliveries = deliveries
    if configured and successful == 0 and event.state == STATE_FIRED:
        # Every configured channel refused. The event stays in the table so the
        # breach is not lost, but it no longer claims to have been delivered.
        event.state = STATE_DELIVERY_FAILED

    log.info(
        "alerts.delivered",
        event_id=str(event.id),
        rule_id=str(rule.id),
        channels=len(deliveries),
        successful=successful,
    )
    await session.flush()
    return deliveries


#: Metric recorded for an event raised outside `alert_rules`. The alert-rule
#: evaluator uses the same name for its own keyword rules, so a single alert
#: history answers "when did a caller say cancel" whichever path noticed.
KEYWORD_EVENT_METRIC = "keyword"

#: Default channel for an event raised without an explicit channel list.
CHANNEL_IN_APP = "in_app"

#: Namespace for the synthetic rule id in `build_body`. A stable UUID per
#: (tenant, source) keeps the alert text comparable across firings without
#: pretending an `alert_rules` row exists.
_RAISED_NAMESPACE = uuid.UUID("6f1b2c1e-9f0a-4c2b-8f3e-1f4a5b6c7d8e")


def raised_rule_view(
    *,
    tenant_id: uuid.UUID,
    name: str,
    metric: str = KEYWORD_EVENT_METRIC,
    observed: float,
    threshold: float = 1.0,
    comparator: str = "gte",
    channels: Sequence[Any] | None = None,
) -> AlertRuleView:
    """A rule view for an event that has no `alert_rules` row behind it."""
    return AlertRuleView(
        id=uuid.uuid5(_RAISED_NAMESPACE, f"{tenant_id}|{name}"),
        name=name,
        metric=metric,
        comparator=comparator,
        threshold=float(threshold),
        window_minutes=0,
        cooldown_minutes=0,
        scope_kind="tenant",
        scope_id=None,
        channels=tuple(channels or ()),
        enabled=True,
        params={},
    )


def raised_dedupe_key(tenant_id: uuid.UUID, seed: str) -> str:
    """Bounded dedupe key for an event with no (rule, bucket, sequence) triplet."""
    raw = f"raised|{tenant_id}|{seed}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


async def raise_alert(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    name: str,
    observed: float,
    seed: str,
    metric: str = KEYWORD_EVENT_METRIC,
    threshold: float = 1.0,
    comparator: str = "gte",
    channels: Sequence[Any] | None = None,
    adapters: dict | None = None,
) -> dict[str, Any]:
    """Write an event for a non-`alert_rules` trigger and deliver it.

    Returns ``{"recorded", "duplicate", "state", "deliveries", "event_id"}``. The
    unique ``(tenant, dedupe_key)`` constraint means the same ``seed`` twice is one
    event and one delivery — the same guarantee the evaluator gets from its
    window bucket, expressed for a trigger that has no window.
    """
    view = raised_rule_view(
        tenant_id=tenant_id,
        name=name,
        metric=metric,
        observed=observed,
        threshold=threshold,
        comparator=comparator,
        # An event raised without a channel list is still a notification: the
        # stored row is what the alerts screen reads. Silence would be the one
        # outcome an operator cannot see.
        channels=tuple(channels or (CHANNEL_IN_APP,)),
    )
    event = AlertEvent(
        tenant_id=tenant_id,
        rule_id=None,
        metric=metric,
        observed_value=float(observed),
        threshold=float(threshold),
        state=STATE_FIRED,
        dedupe_key=raised_dedupe_key(tenant_id, seed),
        deliveries=[],
    )
    savepoint = await session.begin_nested()
    try:
        session.add(event)
        await savepoint.commit()
    except IntegrityError:
        await savepoint.rollback()
        log.info("alerts.raised_duplicate", tenant_id=str(tenant_id), metric=metric)
        return {
            "recorded": False,
            "duplicate": True,
            "state": None,
            "deliveries": [],
            "event_id": None,
        }

    deliveries = await deliver(session, event, view, adapters=adapters)
    return {
        "recorded": True,
        "duplicate": False,
        "state": event.state,
        "deliveries": deliveries,
        "event_id": str(event.id),
        "rule_id": str(view.id),
    }


def alert_action_handler(session: AsyncSession, *, adapters: dict | None = None):
    """Build the auto-action ``alert`` handler.

    The engine calls a handler with ``(call_id, config, context)``. This one turns
    a keyword decision into a real ``AlertEvent`` plus deliveries, and it dedupes
    per ``(rule, call)`` so a caller who says "cancel" twice does not page twice.

    ``config`` may carry ``channels`` (the same shapes ``alert_rules.channels``
    accepts) and an optional ``name``.
    """
    from app.telephony.auto_actions import STATUS_APPLIED

    async def handler(*, call_id, config, context):
        cfg = dict(config or {})
        ctx = dict(context or {})
        rule_name = str(ctx.get("rule") or cfg.get("name") or "keyword rule")
        tenant_id = cfg.get("tenant_id") or ctx.get("tenant_id")
        if tenant_id is None:
            # Without a tenant there is no table this event could belong to, and
            # guessing one would put another tenant's name on the alert.
            return {"skipped": True, "reason": "no_tenant_in_context"}
        result = await raise_alert(
            session,
            tenant_id=uuid.UUID(str(tenant_id)),
            name=rule_name,
            observed=float(cfg.get("observed", 1) or 1),
            seed=f"auto|{rule_name}|{call_id}",
            channels=cfg.get("channels") or ("in_app",),
            adapters=adapters,
        )
        if result["duplicate"]:
            # Reporting `applied` here would claim a page that did not happen.
            return {"status": "skipped", "duplicate": True, "reason": "already_alerted"}
        return {
            "status": STATUS_APPLIED,
            "event_id": result["event_id"],
            "deliveries": result["deliveries"],
            "state": result["state"],
        }

    return handler


def _mask(recipient: str) -> str:
    """Keep a recipient identifiable in the audit trail without storing secrets.

    A webhook URL contains its own token; an email address is personal data. In
    both cases the host (or the domain) is enough to see *where* it went.
    """
    text = (recipient or "").strip()
    if "://" in text:
        host = text.split("://", 1)[1].split("/", 1)[0]
        return f"webhook:{host}"
    if "@" in text:
        return f"email:@{text.rsplit('@', 1)[1]}"
    if text.startswith("+"):
        return f"sms:+**{text[-2:]}" if len(text) > 2 else "sms:+**"
    return "redacted"
