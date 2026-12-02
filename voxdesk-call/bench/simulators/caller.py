"""Bounded caller-persona adapter with an injected async text executor.

No LLM/network implementation or spend guard is included. The seed and
interruption flags are reproducible locally; executor output may not be. Passed
persona and history may be sensitive; the caller must control data sharing.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

_LANG = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*\Z")
CallerExecutor = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class CallerConfig:
    persona: str
    goal: str
    seed: int
    max_turns: int = 5
    interruption_probability: float = 0.0
    language: str = "en"
    switch_language: str | None = None
    switch_at_turn: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.persona, str) or not 1 <= len(self.persona.strip()) <= 2000:
            raise ValueError("invalid persona")
        if not isinstance(self.goal, str) or not 1 <= len(self.goal.strip()) <= 2000:
            raise ValueError("invalid goal")
        if type(self.seed) is not int or not -(2**63) <= self.seed < 2**63:
            raise ValueError("invalid seed")
        if type(self.max_turns) is not int or not 1 <= self.max_turns <= 25:
            raise ValueError("invalid turn limit")
        p = self.interruption_probability
        if type(p) not in (float, int) or not 0 <= p <= 1:
            raise ValueError("invalid interruption probability")
        if not isinstance(self.language, str) or not _LANG.fullmatch(self.language):
            raise ValueError("invalid language")
        if (self.switch_language is None) != (self.switch_at_turn is None):
            raise ValueError("language switch requires language and turn")
        if self.switch_language is not None:
            if not isinstance(self.switch_language, str) or not _LANG.fullmatch(self.switch_language):
                raise ValueError("invalid switch language")
            if type(self.switch_at_turn) is not int or not 0 <= self.switch_at_turn < self.max_turns:
                raise ValueError("invalid language switch turn")


class CallerSimulator:
    def __init__(self, config: CallerConfig, executor: CallerExecutor):
        if not isinstance(config, CallerConfig) or not callable(executor):
            raise ValueError("config and executor required")
        self.config = config
        self.executor = executor
        self._attempts = 0
        self._busy = False
        self._done = False
        self._history: list[dict[str, str]] = []

    async def next_turn(self, agent_message: str) -> dict[str, Any]:
        if self._busy:
            raise RuntimeError("concurrent turns are not supported")
        if self._done or self._attempts >= self.config.max_turns:
            raise RuntimeError("caller finished or turn limit reached")
        if not isinstance(agent_message, str) or len(agent_message) > 4000:
            raise ValueError("invalid agent message")
        index = self._attempts
        # Count attempts before invoking external code; a timeout does not grant
        # unlimited retries. This is not a provider-level monetary budget.
        self._attempts += 1
        self._busy = True
        try:
            digest = hashlib.sha256(f"{self.config.seed}:{index}:interrupt".encode()).digest()
            interrupted = int.from_bytes(digest[:8], "big") / 2**64 < self.config.interruption_probability
            language = (self.config.switch_language if self.config.switch_at_turn is not None
                        and index >= self.config.switch_at_turn else self.config.language)
            history = [dict(item) for item in self._history]
            history.append({"role": "assistant", "content": agent_message})
            request = {"persona": self.config.persona, "goal": self.config.goal,
                       "seed": self.config.seed, "turn_index": index, "language": language,
                       "interrupted": interrupted, "history": history}
            result = await self.executor(request)
            if not isinstance(result, dict) or set(result) != {"utterance", "goal_reached"}:
                raise ValueError("invalid caller response")
            utterance = result["utterance"]
            if not isinstance(utterance, str) or not 1 <= len(utterance.strip()) <= 4000 or type(result["goal_reached"]) is not bool:
                raise ValueError("invalid caller response")
            self._history = history + [{"role": "user", "content": utterance.strip()}]
            self._done = result["goal_reached"]
            return {"turn_index": index, "utterance": utterance.strip(),
                    "goal_reached": self._done, "interrupted": interrupted,
                    "language_requested": language, "provider_execution_verified": False}
        finally:
            self._busy = False
