"""Two injected judge adapters and binary inter-rater agreement.

No provider, network client, pricing, latency or benchmark runner is configured
here. Different model IDs/callbacks are necessary but do not prove independence;
a callback may ignore the requested model or temperature. Outputs are model
claims, not ground truth. Inputs/outputs may contain sensitive data.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Sequence

import yaml

SKILLS = frozenset({"instruction_following", "grounding", "tool_calling", "colloquial_speech"})
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}\Z")
MAX_TURNS = 200
MAX_TRANSCRIPT_CHARS = 50000


@dataclass(frozen=True)
class Rubric:
    skill: str
    version: str
    instructions: str
    criteria: tuple[str, ...]


def load_rubric(path: Path) -> Rubric:
    content = path.read_text(encoding="utf-8")
    if len(content) > 32768:
        raise ValueError("rubric too large")
    raw = yaml.safe_load(content)
    if not isinstance(raw, dict) or set(raw) != {"schema", "skill", "version", "instructions", "criteria"}:
        raise ValueError("invalid rubric fields")
    skill, version, instructions, criteria = (raw[k] for k in ("skill", "version", "instructions", "criteria"))
    if raw["schema"] != "voxdesk.judge_rubric/v1" or not isinstance(skill, str) or skill not in SKILLS:
        raise ValueError("invalid rubric schema or skill")
    if not isinstance(version, str) or not _ID.fullmatch(version):
        raise ValueError("invalid rubric version")
    if not isinstance(instructions, str) or not 1 <= len(instructions.strip()) <= 4000:
        raise ValueError("invalid rubric instructions")
    if not isinstance(criteria, list) or not 1 <= len(criteria) <= 20 or any(
        not isinstance(c, str) or not 1 <= len(c.strip()) <= 500 for c in criteria
    ):
        raise ValueError("invalid rubric criteria")
    return Rubric(skill, version, instructions.strip(), tuple(c.strip() for c in criteria))


JudgeExecutor = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class Judge:
    model_id: str
    executor: JudgeExecutor


def _transcript(turns: Any) -> list[dict[str, str]]:
    if not isinstance(turns, list) or not 1 <= len(turns) <= MAX_TURNS:
        raise ValueError("invalid transcript length")
    total = 0
    cleaned = []
    for turn in turns:
        if not isinstance(turn, dict) or set(turn) != {"role", "content"}:
            raise ValueError("invalid transcript turn")
        if not isinstance(turn["role"], str) or turn["role"] not in {"user", "assistant", "tool"}:
            raise ValueError("invalid role")
        content = turn["content"]
        if not isinstance(content, str) or len(content) > 4000:
            raise ValueError("invalid transcript content")
        total += len(content)
        cleaned.append({"role": turn["role"], "content": content})
    if total > MAX_TRANSCRIPT_CHARS:
        raise ValueError("transcript too large")
    return cleaned


def _verdict(raw: Any, n_turns: int) -> dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) != {"label", "evidence_turns", "rationale"}:
        raise ValueError("invalid judge verdict")
    label, indexes, rationale = raw["label"], raw["evidence_turns"], raw["rationale"]
    if not isinstance(label, str) or label not in {"pass", "fail"} or not isinstance(indexes, list) or not 1 <= len(indexes) <= n_turns:
        raise ValueError("invalid judge label or citations")
    if any(type(x) is not int or not 0 <= x < n_turns for x in indexes) or len(set(indexes)) != len(indexes):
        raise ValueError("invalid judge citations")
    if not isinstance(rationale, str) or not 1 <= len(rationale.strip()) <= 1000:
        raise ValueError("invalid rationale")
    return {"label": label, "evidence_turns": list(indexes), "rationale": rationale.strip()}


async def evaluate_pair(rubric: Rubric, transcript: list[dict[str, str]], judges: tuple[Judge, Judge]) -> dict[str, Any]:
    """Evaluate one item twice with separate injected callbacks; no real-provider proof."""
    if (not isinstance(rubric, Rubric) or not isinstance(rubric.skill, str) or rubric.skill not in SKILLS
            or not isinstance(rubric.version, str) or not _ID.fullmatch(rubric.version)
            or not isinstance(rubric.instructions, str) or not 1 <= len(rubric.instructions.strip()) <= 4000
            or not isinstance(rubric.criteria, tuple) or not 1 <= len(rubric.criteria) <= 20
            or any(not isinstance(c, str) or not 1 <= len(c.strip()) <= 500 for c in rubric.criteria)):
        raise ValueError("invalid rubric")
    if not isinstance(judges, tuple) or len(judges) != 2 or any(not isinstance(j, Judge) for j in judges):
        raise ValueError("two judges required")
    first, second = judges
    for judge in judges:
        if not isinstance(judge.model_id, str) or not _ID.fullmatch(judge.model_id) or not callable(judge.executor):
            raise ValueError("invalid judge")
    if first.model_id == second.model_id or first.executor is second.executor:
        raise ValueError("judges must declare distinct model IDs and callbacks")
    turns = _transcript(transcript)

    async def call(judge: Judge) -> dict[str, Any]:
        # Each callback receives an independent object. Requested settings are
        # metadata, not a guarantee that a provider honors them.
        request = {"model_id": judge.model_id, "temperature": 0,
                   "skill": rubric.skill, "rubric_version": rubric.version,
                   "instructions": rubric.instructions, "criteria": list(rubric.criteria),
                   "transcript": [dict(t) for t in turns]}
        return _verdict(await judge.executor(request), len(turns))

    a, b = await asyncio.gather(call(first), call(second))
    return {"skill": rubric.skill, "rubric_version": rubric.version,
            "judges": [{"model_id": first.model_id, **a}, {"model_id": second.model_id, **b}],
            "independence_verified": False, "provider_execution_verified": False}


def binary_agreement(first: Sequence[str], second: Sequence[str]) -> dict[str, Any]:
    """Unweighted Cohen's kappa for aligned binary labels; undefined is null."""
    if isinstance(first, (str, bytes)) or isinstance(second, (str, bytes)) or len(first) != len(second):
        raise ValueError("ratings must be aligned sequences")
    if any(x not in ("pass", "fail") for x in first) or any(x not in ("pass", "fail") for x in second):
        raise ValueError("ratings must be pass or fail")
    n = len(first)
    if not n:
        return {"n": 0, "observed_agreement": None, "kappa": None, "reason": "no_pairs"}
    observed = sum(a == b for a, b in zip(first, second)) / n
    p1 = first.count("pass") / n
    p2 = second.count("pass") / n
    expected = p1 * p2 + (1 - p1) * (1 - p2)
    if n < 2:
        return {"n": n, "observed_agreement": observed, "kappa": None, "reason": "insufficient_pairs"}
    if abs(1 - expected) < 1e-12:
        return {"n": n, "observed_agreement": observed, "kappa": None, "reason": "constant_marginals"}
    return {"n": n, "observed_agreement": observed, "kappa": (observed - expected) / (1 - expected), "reason": None}
