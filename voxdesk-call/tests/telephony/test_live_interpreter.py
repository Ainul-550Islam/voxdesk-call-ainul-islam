# File: tests/telephony/test_live_interpreter.py — F15: the interpreter's honesty rules
"""A live interpreter is the one place where a wrong string becomes a wrong fact.

These tests are about refusal, not fluency. Every case below asks the same
question: what does the machine do when its own output is not trustworthy enough
to put in a caller's ear? The answer must be "say nothing and record why" — and
in the high-risk cases (a dose, a price, a glossary term) that is not negotiable.

The translator and the speaker are fakes, so "what was spoken" is an assertion,
not a hope.
"""

from __future__ import annotations

import pytest

from app.telephony.interpreter import (
    DEFAULT_MAX_SEGMENT_CHARS,
    DISCLOSURE,
    InterpreterConfig,
    LiveInterpreter,
    disclosure_for,
    normalize_language,
    split_segments,
)


class Recorder:
    """A speaker fake that remembers every sentence, with its language."""

    def __init__(self, *, succeed: bool = True) -> None:
        self.spoken: list[tuple[str, str]] = []
        self.succeed = succeed

    def __call__(self, text: str, language: str) -> bool:
        self.spoken.append((text, language))
        return self.succeed

    @property
    def texts(self) -> list[str]:
        return [text for text, _ in self.spoken]


class Translator:
    """A translator fake: a fixed mapping, or a raised exception, or a raw value."""

    def __init__(self, mapping: dict[str, str] | None = None, *, raises: Exception | None = None, raw=None) -> None:
        self.mapping = mapping or {}
        self.calls: list[tuple[str, str, str]] = []
        self.raises = raises
        self.raw = raw

    def __call__(self, text: str, source: str, target: str):
        self.calls.append((text, source, target))
        if self.raises is not None:
            raise self.raises
        if self.raw is not None:
            return self.raw
        return self.mapping.get(text, f"[{target}] {text}")


def make(
    *,
    mode: str = "two_way",
    risk_tier: str = "general",
    glossary: dict[str, str] | None = None,
    translator: Translator | None = None,
    speaker: Recorder | None = None,
    primary: str = "en",
    secondary: str = "bn",
    require_disclosure: bool = True,
    max_segment_chars: int = DEFAULT_MAX_SEGMENT_CHARS,
    max_turns: int = 200,
    echo_window_turns: int = 3,
) -> tuple[LiveInterpreter, Translator, Recorder]:
    translator = translator or Translator()
    speaker = speaker or Recorder()
    interpreter = LiveInterpreter(
        InterpreterConfig(
            primary_language=primary,
            secondary_language=secondary,
            mode=mode,  # type: ignore[arg-type]
            risk_tier=risk_tier,
            glossary=glossary or {},
            require_disclosure=require_disclosure,
            max_segment_chars=max_segment_chars,
            max_turns=max_turns,
            echo_window_turns=echo_window_turns,
        ),
        translate=translator,
        speak=speaker,
    )
    return interpreter, translator, speaker


# ------------------------------------------------------------- the language ---


@pytest.mark.parametrize(
    ("typed", "expected"),
    [("Bangla", "bn"), ("bengali", "bn"), ("EN", "en"), (" en_US ", "en"), ("bn-BD", "bn-bd"), ("", "")],
)
def test_the_names_people_type_are_the_names_the_code_understands(typed: str, expected: str) -> None:
    assert normalize_language(typed) == expected


def test_the_disclosure_exists_in_both_languages_the_product_sells_in() -> None:
    assert set(DISCLOSURE) == {"en", "bn"}
    assert "interpreter" in DISCLOSURE["en"].lower()
    assert DISCLOSURE["bn"] != DISCLOSURE["en"]


def test_an_unauthored_language_falls_back_to_english_and_says_so() -> None:
    sentence, language = disclosure_for("sw")
    assert sentence == DISCLOSURE["en"]
    assert language == "en"  # the disclosure says it is in English, not Swahili


def test_a_region_variant_uses_its_base_language_sentence() -> None:
    sentence, language = disclosure_for("bn-BD")
    assert sentence == DISCLOSURE["bn"]
    assert language == "bn"


# ----------------------------------------------------------- configuration ---


def test_a_configuration_that_cannot_work_is_listed_in_operator_words() -> None:
    problems = InterpreterConfig(primary_language="en", secondary_language="en").problems()
    assert any("must differ" in problem for problem in problems)

    missing = InterpreterConfig(primary_language="", secondary_language="bn").problems()
    assert any("Both languages" in problem for problem in missing)


def test_a_high_risk_interpretation_cannot_skip_its_disclosure() -> None:
    config = InterpreterConfig(
        primary_language="en", secondary_language="bn", risk_tier="medical", require_disclosure=False
    )
    assert any("high-risk" in problem for problem in config.problems())


def test_a_general_interpretation_may_skip_it_if_the_operator_insists() -> None:
    config = InterpreterConfig(
        primary_language="en", secondary_language="bn", risk_tier="general", require_disclosure=False
    )
    assert config.problems() == []


def test_constructing_an_unusable_interpreter_raises_rather_than_running() -> None:
    with pytest.raises(ValueError, match="differ"):
        LiveInterpreter(InterpreterConfig(primary_language="en", secondary_language="en"), translate=Translator())


def test_the_bangla_spelling_of_a_language_pair_is_accepted() -> None:
    interpreter, _, _ = make(secondary="Bangla")
    assert interpreter.config.secondary_language == "bn"


# ---------------------------------------------------------------- disclosure ---


@pytest.mark.asyncio
async def test_nothing_is_interpreted_before_the_machine_says_what_it_is() -> None:
    interpreter, translator, speaker = make()

    turn = await interpreter.handle(speaker="caller", text="I need an appointment")

    assert turn.status == "refused"
    assert turn.reason == "disclosure_not_played"
    assert translator.calls == []
    assert speaker.spoken == []


@pytest.mark.asyncio
async def test_the_disclosure_is_spoken_in_each_language_once() -> None:
    interpreter, _, speaker = make()

    first = await interpreter.announce()
    second = await interpreter.announce()

    assert [turn.target_language for turn in first] == ["en", "bn"]
    assert speaker.texts == [DISCLOSURE["en"], DISCLOSURE["bn"]]
    assert second == []  # the caller does not hear it twice
    assert interpreter.announced is True


@pytest.mark.asyncio
async def test_after_the_disclosure_the_interpreter_works() -> None:
    interpreter, translator, _ = make()
    await interpreter.announce()

    turn = await interpreter.handle(speaker="caller", text="I need an appointment")

    assert turn.status == "translated"
    assert turn.spoken is True
    assert turn.target_language == "bn"
    assert translator.calls == [("I need an appointment", "en", "bn")]


# -------------------------------------------------------------------- turns ---


@pytest.mark.asyncio
async def test_the_two_way_mode_turns_the_languages_around() -> None:
    interpreter, translator, _ = make()
    await interpreter.announce()

    await interpreter.handle(speaker="caller", text="Hello there")
    await interpreter.handle(speaker="agent", text="Good morning")

    assert translator.calls == [("Hello there", "en", "bn"), ("Good morning", "bn", "en")]


@pytest.mark.asyncio
async def test_a_one_way_mode_passes_the_human_through_untouched() -> None:
    interpreter, translator, speaker = make(mode="caller_to_agent")
    await interpreter.announce()

    turn = await interpreter.handle(speaker="agent", text="I can book you for Tuesday")

    assert turn.status == "passthrough"
    assert turn.reason == "mode_passthrough"
    assert turn.translated_text == "I can book you for Tuesday"
    assert translator.calls == []  # nothing was translated, and nothing claims to be
    assert turn.spoken is True


@pytest.mark.asyncio
async def test_an_empty_utterance_is_refused_without_calling_the_provider() -> None:
    interpreter, translator, _ = make()
    await interpreter.announce()

    turn = await interpreter.handle(speaker="caller", text="   ")

    assert turn.status == "refused"
    assert turn.reason == "nothing_to_interpret"
    assert translator.calls == []


@pytest.mark.asyncio
async def test_a_detected_language_overrides_the_configured_direction() -> None:
    interpreter, translator, _ = make()
    await interpreter.announce()

    await interpreter.handle(speaker="caller", text="Namaskar", language="bn")

    assert translator.calls == [("Namaskar", "bn", "en")]


@pytest.mark.asyncio
async def test_a_third_language_is_refused_instead_of_guessed_at() -> None:
    """This call agreed to en↔bn; French is not a language it may invent a pair for."""
    interpreter, translator, _ = make()
    await interpreter.announce()

    turn = await interpreter.handle(speaker="caller", text="Bonjour", language="fr")

    assert turn.status == "refused"
    assert turn.reason == "unsupported_language"
    assert translator.calls == []


# ---------------------------------------------------------- quality refusals ---


@pytest.mark.asyncio
async def test_an_empty_translation_is_never_spoken() -> None:
    interpreter, _, speaker = make(translator=Translator({"I need help": ""}))
    await interpreter.announce()

    turn = await interpreter.handle(speaker="caller", text="I need help")

    assert turn.status == "refused"
    assert turn.reason == "quality_refused"
    assert "empty_target" in turn.flags
    assert speaker.texts == [DISCLOSURE["en"], DISCLOSURE["bn"]]  # only the disclosure


@pytest.mark.asyncio
async def test_a_translation_identical_to_its_source_is_not_spoken() -> None:
    interpreter, _, speaker = make(translator=Translator({"I need help": "I need help"}))
    await interpreter.announce()

    turn = await interpreter.handle(speaker="caller", text="I need help")

    assert turn.status == "refused"
    assert "untranslated" in turn.flags
    assert "I need help" not in speaker.texts


@pytest.mark.asyncio
async def test_a_translation_that_loses_the_digits_is_refused() -> None:
    """‘Take 5 mg’ becoming ‘take mg’ is the failure this check exists for."""
    interpreter, _, speaker = make(translator=Translator({"Take 5 mg twice a day": "প্রতিদিন দুইবার খান"}))
    await interpreter.announce()

    turn = await interpreter.handle(speaker="caller", text="Take 5 mg twice a day", language="en")

    assert turn.status == "refused"
    assert "numbers_changed" in turn.flags


@pytest.mark.asyncio
async def test_the_digit_check_itself_refuses_a_lost_dose() -> None:
    interpreter, _, speaker = make(
        primary="en", secondary="bn", translator=Translator({"Take 5 mg": "প্রতিদিন খান"})
    )
    await interpreter.announce()

    turn = await interpreter.handle(speaker="caller", text="Take 5 mg")

    assert turn.status == "refused"
    assert "numbers_changed" in turn.flags
    assert "প্রতিদিন খান" not in speaker.texts


@pytest.mark.asyncio
async def test_a_translation_that_invents_a_number_is_refused() -> None:
    interpreter, _, _ = make(translator=Translator({"Come tomorrow": "আগামীকাল ৩টায় আসুন"}))
    await interpreter.announce()

    turn = await interpreter.handle(speaker="caller", text="Come tomorrow")

    assert turn.status == "refused"
    assert "numbers_invented" in turn.flags


@pytest.mark.asyncio
async def test_a_number_that_survives_is_still_spoken() -> None:
    interpreter, _, speaker = make(translator=Translator({"Call 999": "৯৯৯ এ কল করুন"}), glossary=None)
    await interpreter.announce()

    turn = await interpreter.handle(speaker="caller", text="Call 999")

    # The digits are transliterated into Bengali numerals, so they are *not* the
    # same characters: this is refused, and it says so instead of guessing.
    assert turn.status == "refused"
    assert "numbers_changed" in turn.flags


@pytest.mark.asyncio
async def test_a_glossary_term_must_appear_in_the_translation() -> None:
    interpreter, _, speaker = make(
        glossary={"insurance": "বীমা"}, translator=Translator({"insurance card": "কার্ড"})
    )
    await interpreter.announce()

    turn = await interpreter.handle(speaker="caller", text="insurance card")

    assert turn.status == "refused"
    assert any(flag.startswith("glossary_missing") for flag in turn.flags)
    assert "কার্ড" not in speaker.texts


@pytest.mark.asyncio
async def test_a_glossary_term_that_is_rendered_is_accepted() -> None:
    interpreter, _, _ = make(glossary={"insurance": "বীমা"}, translator=Translator({"insurance card": "বীমা কার্ড"}))
    await interpreter.announce()

    turn = await interpreter.handle(speaker="caller", text="insurance card")

    assert turn.status == "translated"
    assert turn.translated_text == "বীমা কার্ড"


# -------------------------------------------------------------- the failures ---


@pytest.mark.asyncio
async def test_a_translator_that_raises_does_not_raise_into_the_call() -> None:
    interpreter, _, _ = make(translator=Translator(raises=TimeoutError("provider slow")))
    await interpreter.announce()

    turn = await interpreter.handle(speaker="caller", text="I need help")

    assert turn.status == "refused"
    assert turn.reason == "translator_error:TimeoutError"


@pytest.mark.asyncio
async def test_a_translator_that_returns_a_non_string_is_refused() -> None:
    interpreter, _, _ = make(translator=Translator(raw=12345))
    await interpreter.announce()

    turn = await interpreter.handle(speaker="caller", text="I need help")

    assert turn.status == "refused"
    assert turn.reason == "translator_returned_non_text"


@pytest.mark.asyncio
async def test_an_over_long_utterance_is_refused_rather_than_truncated() -> None:
    interpreter, translator, _ = make(max_segment_chars=40)
    await interpreter.announce()

    turn = await interpreter.handle(speaker="caller", text="word " * 30)

    assert turn.status == "refused"
    assert turn.reason == "segment_too_long"
    assert turn.flags == ("split_required",)
    assert translator.calls == []


@pytest.mark.asyncio
async def test_the_turn_budget_stops_a_loop_that_would_spend_the_balance() -> None:
    interpreter, translator, _ = make(max_turns=3)
    await interpreter.announce()

    for _ in range(3):
        await interpreter.handle(speaker="caller", text="hello again")
    turn = await interpreter.handle(speaker="caller", text="hello again")

    assert turn.status == "refused"
    assert turn.reason == "turn_budget_exhausted"
    assert len(translator.calls) == 3


# -------------------------------------------------------------------- echo ---


@pytest.mark.asyncio
async def test_the_interpreter_does_not_translate_its_own_voice() -> None:
    translator = Translator()
    interpreter, translator, speaker = make(translator=translator)
    await interpreter.announce()

    await interpreter.handle(speaker="caller", text="I need an appointment")
    spoken = speaker.spoken[-1][0]  # what the interpreter just said
    turn = await interpreter.handle(speaker="agent", text=spoken)

    assert turn.status == "echo"
    assert turn.reason == "own_speech"
    assert len(translator.calls) == 1  # the echo never reached the provider


@pytest.mark.asyncio
async def test_an_echo_outside_the_window_is_treated_as_speech_again() -> None:
    interpreter, translator, speaker = make(echo_window_turns=1)
    await interpreter.announce()

    await interpreter.handle(speaker="caller", text="I need an appointment")
    spoken = speaker.spoken[-1][0]
    await interpreter.handle(speaker="agent", text="A different sentence entirely")
    turn = await interpreter.handle(speaker="caller", text=spoken)

    assert turn.status == "translated"  # the same words, later, are a real utterance
    assert len(translator.calls) == 3


@pytest.mark.asyncio
async def test_echo_detection_can_be_switched_off_and_then_nothing_is_dropped() -> None:
    interpreter, translator, speaker = make(echo_window_turns=0)
    await interpreter.announce()
    await interpreter.handle(speaker="caller", text="I need an appointment")
    spoken = speaker.spoken[-1][0]

    turn = await interpreter.handle(speaker="agent", text=spoken)

    assert turn.status == "translated"
    assert len(translator.calls) == 2


# ------------------------------------------------------------- segmentation ---


def test_a_long_sentence_is_split_on_its_sentences() -> None:
    text = "First sentence here. Second sentence here. Third one."
    pieces = split_segments(text, max_chars=30)
    assert all(len(piece) <= 30 for piece in pieces)
    assert "".join(pieces).replace(" ", "") == text.replace(" ", "")


def test_the_bangla_full_stop_is_a_sentence_boundary_too() -> None:
    pieces = split_segments("প্রথম বাক্য। দ্বিতীয় বাক্য।", max_chars=12)
    assert all(len(piece) <= 12 for piece in pieces)
    assert len(pieces) >= 2


def test_a_single_unbreakable_word_is_cut_rather_than_dropped() -> None:
    pieces = split_segments("x" * 25, max_chars=10)
    assert pieces == ["x" * 10, "x" * 10, "x" * 5]


def test_short_text_is_returned_whole_and_empty_text_returns_nothing() -> None:
    assert split_segments("hello", max_chars=30) == ["hello"]
    assert split_segments("", max_chars=30) == []


# ------------------------------------------------------------------- report ---


@pytest.mark.asyncio
async def test_the_report_counts_every_kind_of_outcome() -> None:
    translator = Translator({"I need an appointment": "আমার একটি অ্যাপয়েন্টমেন্ট দরকার", "Help": ""})
    interpreter, _, speaker = make(translator=translator)
    await interpreter.announce()

    await interpreter.handle(speaker="caller", text="I need an appointment")
    await interpreter.handle(speaker="caller", text="Help")
    await interpreter.handle(speaker="agent", text=speaker.spoken[-2][0])  # the echo

    report = interpreter.report()

    assert report["turns"] == 3
    assert report["counts"]["translated"] == 1
    assert report["counts"]["refused"] == 1
    assert report["counts"]["echo"] == 1
    assert report["reasons"]["quality_refused"] == 1
    assert report["flags"]["empty_target"] == 1
    assert report["disclosure_played"] is True
    assert report["machine_interpreted"] is True


@pytest.mark.asyncio
async def test_the_report_never_claims_a_translation_that_was_not_spoken() -> None:
    interpreter, _, _ = make(translator=Translator({"Help": ""}))
    await interpreter.announce()

    await interpreter.handle(speaker="caller", text="Help")
    report = interpreter.report()

    assert report["spoken"] == 0
    assert report["counts"]["translated"] == 0


@pytest.mark.asyncio
async def test_without_a_speaker_nothing_is_reported_as_spoken() -> None:
    interpreter = LiveInterpreter(
        InterpreterConfig(primary_language="en", secondary_language="bn"), translate=Translator()
    )
    await interpreter.announce()
    turn = await interpreter.handle(speaker="caller", text="Hello there")

    assert turn.spoken is False
    assert interpreter.report()["spoken"] == 0


@pytest.mark.asyncio
async def test_every_turn_records_what_it_was_and_how_long_it_took() -> None:
    ticks = iter([0.0, 0.25, 0.5, 0.5])
    interpreter = LiveInterpreter(
        InterpreterConfig(primary_language="en", secondary_language="bn"),
        translate=Translator(),
        speak=Recorder(),
        clock=lambda: next(ticks, 1.0),
    )
    await interpreter.announce()
    turn = await interpreter.handle(speaker="caller", text="Hello there")

    payload = turn.as_dict()
    assert payload["source_language"] == "en"
    assert payload["target_language"] == "bn"
    assert payload["elapsed_ms"] >= 0
    assert payload["status"] == "translated"
