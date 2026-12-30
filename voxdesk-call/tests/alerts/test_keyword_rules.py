# File: tests/alerts/test_keyword_rules.py — F17: keyword rules, matched live and windowed
"""One matcher, two clocks, one notifier.

A keyword rule is the only alert type whose *subject* is the caller's words, so it
is the only one where the failure modes are about language rather than numbers:

* **"cancel" must not fire on "cancellation"** unless the operator asked for
  substrings. A default substring match turns a monitor into a word cloud.
* **Bengali needs its own boundary rule.** ``\\b`` does not treat ``।`` as a
  boundary, so a Bangla keyword at the end of a sentence would silently miss.
* **The agent's own words are not evidence.** An agent that says "I can't process
  refunds" must not trip a rule watching for "refund".
* **The alert never quotes the caller.** What travels is which *configured*
  keyword hit, so a monitor cannot become a transcript leak.

Both clocks are tested: the windowed evaluator (which the scheduler already runs)
and the live scorer (which reports hits while the call is happening), and both end
in the same ``AlertEvent`` history.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

import app.db.models  # noqa: F401
from app.alerts import evaluator, notifier
from app.alerts.keywords import (
    KEYWORD_METRIC,
    MAX_KEYWORDS,
    MAX_KEYWORD_LENGTH,
    KeywordRuleError,
    KeywordSpec,
    count_matching_turns,
    describe_spec,
    match_keywords,
    matches,
    parse_keyword_params,
)
from app.alerts.models import AlertEvent, AlertRule
from app.db.models import Call, CallStatus, Speaker, Turn
from app.telephony import auto_actions
from app.telephony.live_scoring import MIN_SAMPLES, LiveScore, LiveScorer, Turn as ScoreTurn
from tests.conftest import auth_headers, make_call, make_tenant, make_user


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _spec(**params) -> KeywordSpec:
    return parse_keyword_params({"keywords": ["cancel"], **params})


# ----------------------------------------------------------------- matching ---


def test_a_word_match_does_not_fire_on_a_longer_word():
    spec = _spec()
    assert matches("I want to cancel my appointment", spec) is True
    assert matches("I am cancelling my subscription", spec) is False
    assert matches("cancellation policy please", spec) is False


def test_substring_mode_is_available_when_the_operator_asks_for_it():
    spec = _spec(boundary="substring")
    assert matches("cancellation policy please", spec) is True
    assert matches("I want to cancel", spec) is True


def test_a_bengali_keyword_matches_before_bengali_punctuation():
    """``\\b`` would miss this: ``।`` is not a word character."""
    spec = parse_keyword_params({"keywords": ["বাতিল"]})
    assert matches("আমি আমার অ্যাপয়েন্টমেন্ট বাতিল করতে চাই।", spec) is True
    assert matches("বাতিলকরণ নীতি কী", spec) is False


def test_matching_is_case_insensitive_unless_asked_otherwise():
    assert matches("CANCEL that", _spec()) is True
    strict = _spec(case_sensitive=True)
    assert matches("CANCEL that", strict) is False
    assert matches("cancel that", strict) is True


def test_match_all_requires_every_keyword():
    spec = parse_keyword_params({"keywords": ["refund", "manager"], "match": "all"})
    assert match_keywords("I want a refund from the manager", spec) == ("refund", "manager")
    assert match_keywords("I want a refund", spec) == ()


def test_hits_are_reported_once_and_in_rule_order():
    spec = parse_keyword_params({"keywords": ["refund", "cancel", "manager"]})
    hits = match_keywords("cancel cancel, then refund, then cancel", spec)
    assert hits == ("refund", "cancel")


def test_repeated_keywords_in_the_rule_are_deduplicated_at_parse_time():
    spec = parse_keyword_params({"keywords": ["refund", "Refund", " refund "]})
    assert spec.keywords == ("refund",)


def test_a_comma_separated_string_is_accepted_because_a_form_sends_one():
    spec = parse_keyword_params({"keywords": "cancel, refund ,, "})
    assert spec.keywords == ("cancel", "refund")


def test_count_matching_turns_counts_turns_not_occurrences():
    spec = _spec()
    texts = ["cancel please", "cancel and cancel again", "no thanks", None]
    assert count_matching_turns(texts, spec) == 2


def test_long_text_is_truncated_before_matching():
    spec = _spec()
    assert matches("x" * 5000 + " cancel", spec) is False


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"keywords": []},
        {"keywords": ["   "]},
        {"keywords": [42]},
        {"keywords": "x" * 1, "match": "sometimes"},
        {"keywords": ["ok"], "boundary": "fuzzy"},
        {"keywords": ["a" * (MAX_KEYWORD_LENGTH + 1)]},
        {"keywords": [f"k{index}" for index in range(MAX_KEYWORDS + 1)]},
    ],
)
def test_an_unusable_keyword_configuration_is_refused_with_a_message(params):
    with pytest.raises(KeywordRuleError) as excinfo:
        parse_keyword_params(params)
    assert excinfo.value.code == "ALERT_KEYWORD_RULE_INVALID"
    assert excinfo.value.message


def test_the_description_names_the_words_and_the_threshold_semantics():
    text = describe_spec(parse_keyword_params({"keywords": ["cancel", "refund"]}))
    assert "any of" in text and "cancel" in text and "refund" in text


# ------------------------------------------------------- the windowed clock ---


async def _turns(db, call: Call, texts: list[tuple[str, str]], *, minutes_ago: int = 1) -> None:
    moment = _now() - timedelta(minutes=minutes_ago)
    for speaker, text in texts:
        db.add(
            Turn(
                call_id=call.id,
                speaker=Speaker.USER if speaker == "caller" else Speaker.ASSISTANT,
                text=text,
                created_at=moment,
            )
        )
    await db.commit()


async def _keyword_rule(db, tenant, *, threshold: float = 1.0, cooldown: int = 0, **params):
    rule = AlertRule(
        tenant_id=tenant.id,
        name=f"kw-{uuid.uuid4().hex[:6]}",
        metric=KEYWORD_METRIC,
        comparator="gte",
        threshold=threshold,
        window_minutes=15,
        cooldown_minutes=cooldown,
        channels=["in_app"],
        params={"keywords": ["cancel"], **params},
    )
    db.add(rule)
    await db.commit()
    await db.refresh(rule)
    return rule


async def test_the_sampler_counts_caller_turns_only(db):
    tenant = await make_tenant(db, "Keyword Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    await _turns(
        db,
        call,
        [
            ("caller", "I want to cancel my appointment"),
            ("agent", "I can cancel that for you, one moment"),
            ("caller", "thank you"),
        ],
    )

    value = await evaluator.sample_metric(
        db,
        tenant_id=tenant.id,
        metric=KEYWORD_METRIC,
        window_minutes=15,
        params={"keywords": ["cancel"]},
    )

    assert value == 1.0


async def test_turns_outside_the_window_do_not_count(db):
    tenant = await make_tenant(db, "Window Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    await _turns(db, call, [("caller", "I want to cancel")], minutes_ago=90)

    value = await evaluator.sample_metric(
        db,
        tenant_id=tenant.id,
        metric=KEYWORD_METRIC,
        window_minutes=15,
        params={"keywords": ["cancel"]},
    )

    assert value == 0.0


async def test_an_invalid_rule_raises_rather_than_reporting_zero():
    from app.alerts.keywords import KeywordRuleError

    with pytest.raises(KeywordRuleError):
        parse_keyword_params({"keywords": []})


async def test_evaluating_a_keyword_rule_writes_an_event_with_the_matched_words(db):
    tenant = await make_tenant(db, "Firing Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    await _turns(
        db,
        call,
        [("caller", "I want to cancel"), ("caller", "and I want a refund")],
    )
    rule = await _keyword_rule(db, tenant, keywords=["cancel", "refund"])
    view = evaluator.AlertRuleView.from_row(rule)

    result = await evaluator.evaluate_rule(db, tenant.id, view)
    await db.commit()

    assert result.state == evaluator.STATE_FIRED
    assert result.observed == 2.0
    assert result.detail["matched_keywords"] == ["cancel", "refund"]
    event = await db.get(AlertEvent, result.event_id)
    assert event is not None and event.metric == KEYWORD_METRIC
    # The event stores a count, never the caller's sentence.
    assert "want to cancel" not in repr(event.deliveries)


async def test_below_the_threshold_nothing_fires(db):
    tenant = await make_tenant(db, "Quiet Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    await _turns(db, call, [("caller", "I want to cancel")])
    rule = await _keyword_rule(db, tenant, threshold=3.0)
    view = evaluator.AlertRuleView.from_row(rule)

    result = await evaluator.evaluate_rule(db, tenant.id, view)

    assert result.state is None
    assert result.observed == 1.0


async def test_a_broken_keyword_rule_is_visible_and_does_not_fire(db):
    tenant = await make_tenant(db, "Broken Clinic")
    rule = AlertRule(
        tenant_id=tenant.id,
        name="broken",
        metric=KEYWORD_METRIC,
        comparator="gte",
        threshold=1,
        window_minutes=15,
        cooldown_minutes=0,
        channels=["in_app"],
        params={"keywords": []},
    )
    db.add(rule)
    await db.commit()
    await db.refresh(rule)

    result = await evaluator.evaluate_rule(db, tenant.id, evaluator.AlertRuleView.from_row(rule))

    assert result.state is None
    assert "invalid_params" in result.detail
    assert (await db.execute(select(AlertEvent))).scalars().all() == []


async def test_the_cooldown_still_applies_to_keyword_rules(db):
    tenant = await make_tenant(db, "Cooldown Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    await _turns(db, call, [("caller", "I want to cancel")])
    rule = await _keyword_rule(db, tenant, cooldown=60)
    view = evaluator.AlertRuleView.from_row(rule)

    first = await evaluator.evaluate_rule(db, tenant.id, view)
    second = await evaluator.evaluate_rule(db, tenant.id, view, now=_now() + timedelta(minutes=1))
    await db.commit()

    assert first.state == evaluator.STATE_FIRED
    assert second.state == evaluator.STATE_COOLDOWN


def test_a_keyword_rule_describes_itself_in_words():
    from datetime import datetime as _dt

    view = evaluator.AlertRuleView(
        id=uuid.uuid4(),
        name="cancel watch",
        metric=KEYWORD_METRIC,
        comparator="gte",
        threshold=2,
        window_minutes=15,
        cooldown_minutes=30,
        params={"keywords": ["cancel"]},
    )
    text = evaluator.describe(view)
    assert "keyword" in text and "cancel" in text and "matching turns" in text
    assert isinstance(_dt.now(), _dt)


# ------------------------------------------------------------ the live clock ---


def test_the_live_scorer_reports_caller_keywords_once():
    scorer = LiveScorer(keywords=parse_keyword_params({"keywords": ["cancel", "refund"]}))
    scorer.observe("c1", ScoreTurn(speaker="caller", text="I want to cancel"))
    scorer.observe("c1", ScoreTurn(speaker="agent", text="I cannot cancel that"))
    scorer.observe("c1", ScoreTurn(speaker="caller", text="cancel it, and a refund"))

    assert scorer.keyword_hits("c1") == ("cancel", "refund")


def test_hits_survive_when_there_are_too_few_turns_for_a_score():
    scorer = LiveScorer(keywords=parse_keyword_params({"keywords": ["cancel"]}))
    score = scorer.observe("c1", ScoreTurn(speaker="caller", text="cancel please"))

    assert score is None  # fewer than MIN_SAMPLES
    assert scorer.keyword_hits("c1") == ("cancel",)


def test_the_hit_list_is_capped_and_cleared_with_the_call():
    spec = parse_keyword_params({"keywords": [f"w{index}" for index in range(8)]})
    scorer = LiveScorer(keywords=spec, max_keyword_hits=2)
    for index in range(8):
        scorer.observe("c1", ScoreTurn(speaker="caller", text=f"w{index} here"))

    assert len(scorer.keyword_hits("c1")) == 2

    scorer.forget("c1")
    assert scorer.keyword_hits("c1") == ()


def test_the_polled_score_and_the_observed_score_agree_about_the_hits():
    """`current()` is the accessor a poller reads; it must not lose the words."""
    scorer = LiveScorer(keywords=parse_keyword_params({"keywords": ["cancel"]}))
    for text in ("I want to cancel", "ok", "bye"):
        scorer.observe("c1", ScoreTurn(speaker="caller", text=text))

    polled = scorer.current("c1")

    assert polled is not None
    assert polled.keyword_hits == ("cancel",)
    assert polled.as_dict()["keyword_hits"] == ["cancel"]


def test_a_scorer_without_keywords_reports_none_and_matches_nothing():
    scorer = LiveScorer()
    scorer.observe("c1", ScoreTurn(speaker="caller", text="I want to cancel"))
    assert scorer.keyword_hits("c1") == ()


def test_the_score_payload_carries_the_hits_in_its_wire_shape():
    score = LiveScore(
        score=80,
        band="ok",
        components={},
        weights={},
        sample_count=4,
        keyword_hits=("cancel",),
    )
    assert score.as_dict()["keyword_hits"] == ["cancel"]


def test_min_samples_is_still_three():
    """The live keyword watch must not quietly change the scoring threshold."""
    assert MIN_SAMPLES == 3


# ----------------------------------------------------- raised events + action ---


async def test_raising_an_alert_outside_alert_rules_writes_one_event(db):
    tenant = await make_tenant(db, "Raised Clinic")

    first = await notifier.raise_alert(
        db, tenant_id=tenant.id, name="cancel watch", observed=1.0, seed="auto|rule|c1"
    )
    await db.commit()
    second = await notifier.raise_alert(
        db, tenant_id=tenant.id, name="cancel watch", observed=1.0, seed="auto|rule|c1"
    )
    await db.commit()

    assert first["recorded"] is True
    assert first["state"] == notifier.STATE_FIRED
    assert second["duplicate"] is True
    rows = (await db.execute(select(AlertEvent))).scalars().all()
    assert len(rows) == 1
    # The in_app channel needs no recipient: the stored event *is* the notification.
    assert first["deliveries"][0]["channel"] == "in_app"
    assert first["deliveries"][0]["status"] == notifier.STATUS_ACCEPTED


async def test_the_auto_action_alert_handler_turns_a_keyword_decision_into_an_event(db):
    """The `alert` action used to be skipped on every path: no handler existed."""
    tenant = await make_tenant(db, "Auto Clinic")
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    rule = auto_actions.RuleView(
        id=uuid.uuid4(),
        name="cancel watch",
        trigger="keyword",
        action="alert",
        keywords=("cancel",),
        action_config={"channels": ["in_app"]},
        enabled=True,
        max_per_call=1,
    )
    signal = auto_actions.Signal(text="I want to cancel my appointment")

    decisions = await auto_actions.run_auto_actions(
        db,
        tenant_id=tenant.id,
        call_id=call.id,
        rules=[rule],
        signal=signal,
        handlers={"alert": notifier.alert_action_handler(db)},
        context={"tenant_id": str(tenant.id)},
    )
    await db.commit()

    assert len(decisions) == 1
    assert decisions[0].status == auto_actions.STATUS_APPLIED
    events = (await db.execute(select(AlertEvent))).scalars().all()
    assert len(events) == 1
    assert events[0].metric == KEYWORD_METRIC


async def test_the_alert_handler_refuses_to_guess_a_tenant(db):
    handler = notifier.alert_action_handler(db)
    result = await handler(call_id=uuid.uuid4(), config={}, context={"rule": "x"})
    assert result.get("skipped") is True
    assert result.get("reason") == "no_tenant_in_context"


# ------------------------------------------------------------------ the API ---


async def _headers(client, db, tenant):
    user = await make_user(db, tenant, __import__("app.db.models", fromlist=["UserRole"]).UserRole.OWNER)
    return await auth_headers(client, user)


async def test_a_keyword_rule_can_be_created_through_the_api(client, db):
    tenant = await make_tenant(db, "API Clinic")
    headers = await _headers(client, db, tenant)

    resp = await client.post(
        "/api/alerts/rules",
        json={
            "name": "cancel watch",
            "metric": "keyword",
            "comparator": "gte",
            "threshold": 1,
            "params": {"keywords": ["cancel", "refund"]},
            "channels": ["in_app"],
        },
        headers=headers,
    )

    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["params"]["keywords"] == ["cancel", "refund"]
    assert "keyword" in body["description"]


async def test_a_keyword_rule_without_keywords_is_refused(client, db):
    tenant = await make_tenant(db, "API Clinic")
    headers = await _headers(client, db, tenant)

    resp = await client.post(
        "/api/alerts/rules",
        json={
            "name": "empty",
            "metric": "keyword",
            "comparator": "gte",
            "threshold": 1,
            "params": {},
        },
        headers=headers,
    )

    assert resp.status_code == 422
    assert "keyword" in resp.text.lower()


async def test_params_on_a_non_keyword_rule_are_refused(client, db):
    tenant = await make_tenant(db, "API Clinic")
    headers = await _headers(client, db, tenant)

    resp = await client.post(
        "/api/alerts/rules",
        json={
            "name": "latency",
            "metric": "p95_latency",
            "comparator": "gt",
            "threshold": 2500,
            "params": {"keywords": ["cancel"]},
        },
        headers=headers,
    )

    assert resp.status_code == 422


async def test_the_listing_publishes_the_keyword_metric_and_the_params(client, db):
    tenant = await make_tenant(db, "API Clinic")
    headers = await _headers(client, db, tenant)
    await client.post(
        "/api/alerts/rules",
        json={
            "name": "cancel watch",
            "metric": "keyword",
            "comparator": "gte",
            "threshold": 1,
            "params": {"keywords": ["cancel"]},
        },
        headers=headers,
    )

    resp = await client.get("/api/alerts/rules", headers=headers)

    body = resp.json()
    assert "keyword" in body["metrics"]
    assert body["rules"][0]["params"] == {"keywords": ["cancel"]}


async def test_patching_a_keyword_rule_to_an_empty_list_is_refused(client, db):
    tenant = await make_tenant(db, "API Clinic")
    headers = await _headers(client, db, tenant)
    created = await client.post(
        "/api/alerts/rules",
        json={
            "name": "cancel watch",
            "metric": "keyword",
            "comparator": "gte",
            "threshold": 1,
            "params": {"keywords": ["cancel"]},
        },
        headers=headers,
    )
    rule_id = created.json()["id"]

    resp = await client.patch(
        f"/api/alerts/rules/{rule_id}",
        json={"params": {"keywords": []}},
        headers=headers,
    )

    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "ALERT_KEYWORD_RULE_INVALID"


async def test_test_fire_samples_the_callers_words(client, db):
    tenant = await make_tenant(db, "API Clinic")
    headers = await _headers(client, db, tenant)
    call = await make_call(db, tenant, status=CallStatus.IN_PROGRESS)
    await _turns(db, call, [("caller", "please cancel it")])
    created = await client.post(
        "/api/alerts/rules",
        json={
            "name": "cancel watch",
            "metric": "keyword",
            "comparator": "gte",
            "threshold": 1,
            "params": {"keywords": ["cancel"]},
        },
        headers=headers,
    )
    rule_id = created.json()["id"]

    resp = await client.post(
        f"/api/alerts/rules/{rule_id}/test-fire", json={}, headers=headers
    )

    body = resp.json()
    assert resp.status_code == 200
    assert body["observed"] == 1.0
    assert body["would_breach"] is True
    assert body["recorded"] is False  # a dry run never writes
