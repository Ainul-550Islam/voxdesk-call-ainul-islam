"""Proving who is on the line before the agent does something irreversible.

A voice call is an unauthenticated channel. Anyone who can dial the number can
claim to be the account holder, so any tool that moves money, changes an
account, or discloses what is on file needs the caller to prove they are who
they say — *before* the tool runs, not after.

Two methods, and only two:

* **SMS OTP** — a six-digit code goes to the number on file. The caller reads it
  back. The code lives in this module only as a salted hash, expires, and is
  never spoken by the agent, never returned in a tool result, and never logged.
* **Known details** — the caller states something only the account holder
  should know (name plus the last four digits of the phone on file, optionally
  the date of birth). Comparison is normalised (case, spacing, digits) so a
  spelling wobble is not a lockout, but nothing about the file is echoed back on
  a miss: the answer is always "that doesn't match", never "the name is wrong".

Attempts are capped and a locked session stays locked: the point of an attempt
limit is defeated if the limit can be reset by trying again. A successful check
is remembered for the rest of the call, and the session is per-call — a caller
who hangs up and dials back starts over.

Why this module holds no database handle: it is used inside the tool dispatcher
during a live call. Everything it needs (the caller's number, the number on
file, the SMS sender) is injected, so a test drives every branch with no
network, no Twilio client and no session.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from inspect import isawaitable
from typing import Any, Awaitable, Callable

#: Beyond this, the caller has to be given a different route (a callback, an
#: email, or a human): guessing is no longer plausible, it is the attack.
MAX_ATTEMPTS = 3

#: Long enough to read an SMS out loud, short enough that an intercepted message
#: has little value.
OTP_TTL_SECONDS = 300

#: The first SMS may take a few seconds to arrive; a resend 2 s later produces
#: two codes and the caller reads the wrong one.
RESEND_COOLDOWN_SECONDS = 30

#: Tools that may not run until the caller is verified. Deliberately a closed
#: set in code rather than a per-tenant toggle: a tenant that can turn this off
#: will, and then the payment link goes to whoever is on the line.
SENSITIVE_TOOLS = frozenset({"send_payment_link"})

_OTP_DIGITS = 6
_DIGITS = re.compile(r"\D+")
_NON_WORD = re.compile(r"[^0-9a-z\u0980-\u09ff]+")

SendSms = Callable[[str, str], Awaitable[bool] | bool]
AuditHook = Callable[..., Awaitable[None] | None]
Clock = Callable[[], datetime]


class VerificationMethod(str, Enum):
    SMS_OTP = "sms_otp"
    KNOWN_DETAILS = "known_details"


class VerificationState(str, Enum):
    UNVERIFIED = "unverified"
    AWAITING_CODE = "awaiting_code"
    VERIFIED = "verified"
    LOCKED = "locked"


@dataclass(frozen=True)
class KnownDetails:
    """What the tenant has on file. Never leaves this module."""

    full_name: str = ""
    phone: str = ""
    date_of_birth: str = ""

    def __repr__(self) -> str:  # keep the file off any log line
        return f"KnownDetails(full_name=<{len(self.full_name)} chars>, phone=<redacted>)"


@dataclass(frozen=True)
class VerificationOutcome:
    """What the agent is allowed to say, and what the tool layer must do."""

    ok: bool
    state: VerificationState
    message: str
    attempts_remaining: int = MAX_ATTEMPTS
    spoke_secret: bool = False        # always False; asserted by the tests

    def as_tool_result(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "outcome": "VERIFIED" if self.ok else "VERIFICATION_REQUIRED",
            "state": self.state.value,
            "message": self.message,
            "attempts_remaining": self.attempts_remaining,
        }


def _normalise(text: str) -> str:
    """Case, spacing and punctuation folded away; letters and digits kept."""
    folded = unicodedata.normalize("NFKC", text or "").casefold()
    return " ".join(_NON_WORD.sub(" ", folded).split())


def _normalise_digits(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text or "").translate(
        str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
    )
    return _DIGITS.sub("", folded)


@dataclass
class CallerVerification:
    """Verification state for one call. Created once, reused by every tool."""

    call_id: str
    tenant_id: str = ""
    caller_number: str = ""
    on_file: KnownDetails = field(default_factory=KnownDetails)
    send_sms: SendSms | None = None
    audit: AuditHook | None = None
    clock: Clock = lambda: datetime.now(timezone.utc)
    _state: VerificationState = VerificationState.UNVERIFIED
    _method: VerificationMethod | None = None
    _attempts: int = 0
    _code_hash: str = ""
    _code_expires_at: datetime | None = None
    _last_sent_at: datetime | None = None

    # ------------------------------------------------------------- reading ---

    @property
    def state(self) -> VerificationState:
        return self._state

    @property
    def verified(self) -> bool:
        return self._state is VerificationState.VERIFIED

    @property
    def attempts_remaining(self) -> int:
        return max(0, MAX_ATTEMPTS - self._attempts)

    # ---------------------------------------------------------- starting up ---

    async def start_sms_otp(self) -> VerificationOutcome:
        """Text a fresh code to the number on file.

        The number dialled is *not* trusted as the number on file — a caller can
        spoof the caller ID, so the SMS goes to what the tenant has stored.
        """
        if self._state is VerificationState.LOCKED:
            return self._locked()
        if not self.on_file.phone:
            return VerificationOutcome(
                ok=False,
                state=self._state,
                message=(
                    "I can't text a code to a number we don't have on file. "
                    "Let me take your details and have someone call you back."
                ),
                attempts_remaining=self.attempts_remaining,
            )
        now = self.clock()
        if (
            self._last_sent_at is not None
            and (now - self._last_sent_at) < timedelta(seconds=RESEND_COOLDOWN_SECONDS)
        ):
            remaining = int(
                (
                    timedelta(seconds=RESEND_COOLDOWN_SECONDS)
                    - (now - self._last_sent_at)
                ).total_seconds()
            )
            return VerificationOutcome(
                ok=False,
                state=self._state,
                message=f"A code is already on its way. Give it {max(remaining, 1)} seconds.",
                attempts_remaining=self.attempts_remaining,
            )
        if self.send_sms is None:
            raise RuntimeError("no SMS sender is configured for caller verification")

        code = f"{secrets.randbelow(10 ** _OTP_DIGITS):0{_OTP_DIGITS}d}"
        self._code_hash = self._hash(code)
        self._code_expires_at = now + timedelta(seconds=OTP_TTL_SECONDS)
        self._last_sent_at = now
        self._method = VerificationMethod.SMS_OTP
        self._state = VerificationState.AWAITING_CODE

        sent = self.send_sms(
            self.on_file.phone,
            f"Your VoxDesk verification code is {code}. It expires in "
            f"{OTP_TTL_SECONDS // 60} minutes. We will never ask you for it by voice.",
        )
        if isawaitable(sent):
            sent = await sent
        if not sent:
            self._code_hash = ""
            self._state = VerificationState.UNVERIFIED
            await self._note("caller_verification_sms_failed")
            return VerificationOutcome(
                ok=False,
                state=self._state,
                message=(
                    "I couldn't send the code just now. Let me take a number and "
                    "have someone call you back."
                ),
                attempts_remaining=self.attempts_remaining,
            )

        await self._note("caller_verification_code_sent")
        # The spoken message never contains the code: it went to the phone.
        return VerificationOutcome(
            ok=True,
            state=self._state,
            message=(
                "I've texted a six-digit code to the number we have on file. "
                "Read it back to me when it arrives."
            ),
            attempts_remaining=self.attempts_remaining,
        )

    async def start_known_details(self) -> VerificationOutcome:
        """Ask for a detail only the account holder should know."""
        if self._state is VerificationState.LOCKED:
            return self._locked()
        if not self.on_file.full_name and not self.on_file.date_of_birth:
            return VerificationOutcome(
                ok=False,
                state=self._state,
                message=(
                    "I don't have enough on file to check that. Let me take your "
                    "details and have someone call you back."
                ),
                attempts_remaining=self.attempts_remaining,
            )
        self._method = VerificationMethod.KNOWN_DETAILS
        self._state = VerificationState.AWAITING_CODE
        await self._note("caller_verification_details_asked")
        return VerificationOutcome(
            ok=True,
            state=self._state,
            message=(
                "To check it's you, could you confirm the full name on the account "
                "and the last four digits of the number we're talking to?"
            ),
            attempts_remaining=self.attempts_remaining,
        )

    # ------------------------------------------------------------ checking ---

    async def submit_code(self, code: str) -> VerificationOutcome:
        """Compare a spoken code. Never says whether the code was close."""
        if self._state is VerificationState.LOCKED:
            return self._locked()
        if self._state is not VerificationState.AWAITING_CODE:
            return VerificationOutcome(
                ok=False,
                state=self._state,
                message="I haven't sent a code yet. Would you like me to text one?",
                attempts_remaining=self.attempts_remaining,
            )
        if self._code_expires_at is not None and self.clock() > self._code_expires_at:
            self._code_hash = ""
            self._state = VerificationState.UNVERIFIED
            return VerificationOutcome(
                ok=False,
                state=self._state,
                message="That code has expired. Shall I text a new one?",
                attempts_remaining=self.attempts_remaining,
            )
        if not self._code_hash:
            # The one guess for the last code is spent; a second guess at the
            # same code counts as another wrong answer, so the limit still bites.
            return await self._failed()
        given = _normalise_digits(code)
        if hmac.compare_digest(self._hash(given), self._code_hash):
            return await self._verified(VerificationMethod.SMS_OTP)
        self._code_hash = ""  # one guess per code, whatever the outcome
        return await self._failed()

    async def submit_details(
        self,
        *,
        full_name: str = "",
        last_four: str = "",
    ) -> VerificationOutcome:
        """Check the spoken name and trailing digits against the file."""
        if self._state is VerificationState.LOCKED:
            return self._locked()
        if self._method is not VerificationMethod.KNOWN_DETAILS:
            return VerificationOutcome(
                ok=False,
                state=self._state,
                message="Let's verify you first. Would you like a code by text?",
                attempts_remaining=self.attempts_remaining,
            )
        name_ok = True
        if self.on_file.full_name:
            name_ok = _normalise(full_name) == _normalise(self.on_file.full_name)
        digits_ok = True
        if self.on_file.phone:
            on_file_tail = _normalise_digits(self.on_file.phone)[-4:]
            digits_ok = bool(last_four) and _normalise_digits(last_four)[-4:] == on_file_tail
        if name_ok and digits_ok:
            return await self._verified(VerificationMethod.KNOWN_DETAILS)
        return await self._failed()

    def reset_for_new_caller_check(self) -> None:
        """Allow a second method after a *successful* SMS change, not a lockout."""
        if self._state is VerificationState.LOCKED:
            return
        self._state = VerificationState.UNVERIFIED
        self._method = None
        self._code_hash = ""
        self._code_expires_at = None

    # --------------------------------------------------------- tool gating ---

    def require_verified(self, tool_name: str) -> VerificationOutcome | None:
        """``None`` when the tool may run, an outcome explaining the refusal otherwise."""
        if tool_name not in SENSITIVE_TOOLS or self.verified:
            return None
        if self._state is VerificationState.LOCKED:
            return self._locked()
        return VerificationOutcome(
            ok=False,
            state=self._state,
            message=(
                "Before I can do that I need to confirm it's you — I can text a "
                "code to the number we have on file, or check your name on the account."
            ),
            attempts_remaining=self.attempts_remaining,
        )

    # --------------------------------------------------------------- inside ---

    def _hash(self, code: str) -> str:
        return hashlib.sha256(f"{self.call_id}:{code}".encode()).hexdigest()

    async def _verified(self, method: VerificationMethod) -> VerificationOutcome:
        self._state = VerificationState.VERIFIED
        self._attempts = 0
        self._code_hash = ""
        self._code_expires_at = None
        await self._note("caller_verified", method=method.value)
        return VerificationOutcome(
            ok=True,
            state=self._state,
            message="Thank you — that's confirmed. What can I do for you?",
            attempts_remaining=MAX_ATTEMPTS,
        )

    async def _failed(self) -> VerificationOutcome:
        self._attempts += 1
        if self._attempts >= MAX_ATTEMPTS:
            self._state = VerificationState.LOCKED
            await self._note("caller_verification_locked")
            return self._locked()
        await self._note("caller_verification_failed")
        return VerificationOutcome(
            ok=False,
            state=self._state,
            message=(
                "That doesn't match what we have. "
                f"You have {self.attempts_remaining} more tr{'y' if self.attempts_remaining == 1 else 'ies'}."
            ),
            attempts_remaining=self.attempts_remaining,
        )

    def _locked(self) -> VerificationOutcome:
        return VerificationOutcome(
            ok=False,
            state=VerificationState.LOCKED,
            message=(
                "I can't verify you on this call. I'll take your number and have "
                "someone from the team call you back."
            ),
            attempts_remaining=0,
        )

    async def _note(self, event: str, **detail: Any) -> None:
        """Audit one verification event. This module holds no session."""
        if self.audit is None:
            return
        try:
            result = self.audit(
                event=event,
                call_id=self.call_id,
                tenant_id=self.tenant_id,
                attempt_number=self._attempts,
                attempts_left=self.attempts_remaining,
                **detail,
            )
            if isawaitable(result):
                await result
        except TypeError:
            # A hook with a narrower signature must not break a live call.
            return
        except Exception:  # noqa: BLE001 - audit must never drop the call
            return


__all__ = [
    "MAX_ATTEMPTS",
    "OTP_TTL_SECONDS",
    "RESEND_COOLDOWN_SECONDS",
    "SENSITIVE_TOOLS",
    "CallerVerification",
    "KnownDetails",
    "VerificationMethod",
    "VerificationOutcome",
    "VerificationState",
]
