"""The two screening questionnaires, in code (Phase 18, design C4).

**EPDS** -- Edinburgh Postnatal Depression Scale. Cox JL, Holden JM, Sagovsky R.
Detection of postnatal depression: development of the 10-item Edinburgh
Postnatal Depression Scale. *Br J Psychiatry* 1987;150:782-786. © The Royal
College of Psychiatrists 1987. The scale's own notice allows it to be
reproduced without further permission provided the authors, the title and the
source of the paper are quoted in every reproduced copy (``EPDS.notice``
carries them on every payload). **Commercial digital use is to be confirmed
with the copyright holder before go-live** (design §9). Ten items, each scored
0-3; items 1, 2 and 4 are scored 0-3 from the top option down, items 3 and
5-10 are reverse-scored (3-0). Item 10 is the self-harm question. Threshold:
13 or more (Cox 1987's 12/13 cut-off for probable major depression).

**PHQ-9** -- Patient Health Questionnaire-9. Kroenke K, Spitzer RL, Williams JB.
The PHQ-9: validity of a brief depression severity measure. *J Gen Intern Med*
2001;16(9):606-613. Developed by Drs. Robert L. Spitzer, Janet B.W. Williams,
Kurt Kroenke and colleagues, with an educational grant from Pfizer Inc. "No
permission required to reproduce, translate, display or distribute"
(phqscreeners.com). Nine items scored 0-3 (total 0-27), plus an unscored
difficulty question. Item 9 is the self-harm question. Severity bands 5, 10,
15, 20 (Kroenke 2001); follow-up threshold 10 or more.

**Languages: English only for both, in this phase.** EPDS stays English until a
published, validated Urdu translation is sourced and cited -- a home-made
translation invalidates a psychometric scale. PHQ-9 has an official Urdu
translation on phqscreeners.com, but it could not be fetched from the build
environment (no network to that site): it must be transcribed from the
official file, never re-translated, before ``ur`` is offered (deferred, design
doc).

The cut-offs above are the original papers'. Validated Pakistani cut-offs
differ and both are listed for clinical review (design §9). **Not reviewed by an
obstetrician or a psychiatrist.**
"""

from __future__ import annotations

from dataclasses import dataclass, field

EPDS = "epds"
PHQ9 = "phq9"


@dataclass(frozen=True)
class Option:
    text: str
    score: int


@dataclass(frozen=True)
class Item:
    number: int
    text: str
    options: tuple[Option, ...]
    scored: bool = True
    self_harm: bool = False

    def score_of(self, index: int) -> int:
        return self.options[index].score


@dataclass(frozen=True)
class Band:
    low: int
    high: int
    label: str


@dataclass(frozen=True)
class Instrument:
    code: str
    name: str
    short_name: str
    languages: tuple[str, ...]
    instructions: str
    items: tuple[Item, ...]
    threshold: int
    threshold_note: str
    citation: str
    notice: str
    licence: str
    bands: tuple[Band, ...] = field(default=())
    # How many items must be answered (an optional unscored item may follow).
    required_items: int = 0

    @property
    def scored_items(self) -> tuple[Item, ...]:
        return tuple(item for item in self.items if item.scored)

    @property
    def max_score(self) -> int:
        return sum(max(o.score for o in item.options) for item in self.scored_items)

    @property
    def self_harm_item(self) -> Item:
        return next(item for item in self.items if item.self_harm)


def _forward(*texts: str) -> tuple[Option, ...]:
    return tuple(Option(text, score) for score, text in enumerate(texts))


def _reverse(*texts: str) -> tuple[Option, ...]:
    return tuple(Option(text, len(texts) - 1 - index) for index, text in enumerate(texts))


EPDS_INSTRUMENT = Instrument(
    code=EPDS,
    name="Edinburgh Postnatal Depression Scale",
    short_name="EPDS",
    languages=("en",),
    instructions=(
        "As you are pregnant or have recently had a baby, we would like to know how you are feeling. Please "
        "choose the answer that comes closest to how you have felt IN THE PAST 7 DAYS, not just how you feel today."
    ),
    items=(
        Item(
            1,
            "I have been able to laugh and see the funny side of things",
            _forward("As much as I always could", "Not quite so much now", "Definitely not so much now", "Not at all"),
        ),
        Item(
            2,
            "I have looked forward with enjoyment to things",
            _forward(
                "As much as I ever did",
                "Rather less than I used to",
                "Definitely less than I used to",
                "Hardly at all",
            ),
        ),
        Item(
            3,
            "I have blamed myself unnecessarily when things went wrong",
            _reverse("Yes, most of the time", "Yes, some of the time", "Not very often", "No, never"),
        ),
        Item(
            4,
            "I have been anxious or worried for no good reason",
            _forward("No, not at all", "Hardly ever", "Yes, sometimes", "Yes, very often"),
        ),
        Item(
            5,
            "I have felt scared or panicky for no very good reason",
            _reverse("Yes, quite a lot", "Yes, sometimes", "No, not much", "No, not at all"),
        ),
        Item(
            6,
            "Things have been getting on top of me",
            _reverse(
                "Yes, most of the time I haven't been able to cope at all",
                "Yes, sometimes I haven't been coping as well as usual",
                "No, most of the time I have coped quite well",
                "No, I have been coping as well as ever",
            ),
        ),
        Item(
            7,
            "I have been so unhappy that I have had difficulty sleeping",
            _reverse("Yes, most of the time", "Yes, sometimes", "Not very often", "No, not at all"),
        ),
        Item(
            8,
            "I have felt sad or miserable",
            _reverse("Yes, most of the time", "Yes, quite often", "Not very often", "No, not at all"),
        ),
        Item(
            9,
            "I have been so unhappy that I have been crying",
            _reverse("Yes, most of the time", "Yes, quite often", "Only occasionally", "No, never"),
        ),
        Item(
            10,
            "The thought of harming myself has occurred to me",
            _reverse("Yes, quite often", "Sometimes", "Hardly ever", "Never"),
            self_harm=True,
        ),
    ),
    threshold=13,
    threshold_note="13 or more: Cox, Holden & Sagovsky 1987, the 12/13 cut-off for probable major depression.",
    citation=(
        "Cox JL, Holden JM, Sagovsky R. Detection of postnatal depression: development of the 10-item Edinburgh "
        "Postnatal Depression Scale. Br J Psychiatry 1987;150:782-786."
    ),
    notice=(
        "Edinburgh Postnatal Depression Scale (EPDS). Source: Cox JL, Holden JM, Sagovsky R. Detection of "
        "postnatal depression: development of the 10-item Edinburgh Postnatal Depression Scale. British Journal "
        "of Psychiatry 1987;150:782-786. © The Royal College of Psychiatrists 1987."
    ),
    licence=(
        "May be reproduced without further permission provided the authors, title and source of the paper are "
        "quoted in all reproduced copies. Commercial digital use to be confirmed with the Royal College of "
        "Psychiatrists before go-live."
    ),
    required_items=10,
)

_PHQ_OPTIONS = _forward("Not at all", "Several days", "More than half the days", "Nearly every day")

PHQ9_INSTRUMENT = Instrument(
    code=PHQ9,
    name="Patient Health Questionnaire-9",
    short_name="PHQ-9",
    languages=("en",),
    instructions="Over the last 2 weeks, how often have you been bothered by any of the following problems?",
    items=(
        Item(1, "Little interest or pleasure in doing things", _PHQ_OPTIONS),
        Item(2, "Feeling down, depressed, or hopeless", _PHQ_OPTIONS),
        Item(3, "Trouble falling or staying asleep, or sleeping too much", _PHQ_OPTIONS),
        Item(4, "Feeling tired or having little energy", _PHQ_OPTIONS),
        Item(5, "Poor appetite or overeating", _PHQ_OPTIONS),
        Item(
            6,
            "Feeling bad about yourself -- or that you are a failure or have let yourself or your family down",
            _PHQ_OPTIONS,
        ),
        Item(
            7,
            "Trouble concentrating on things, such as reading the newspaper or watching television",
            _PHQ_OPTIONS,
        ),
        Item(
            8,
            "Moving or speaking so slowly that other people could have noticed? Or the opposite -- being so "
            "fidgety or restless that you have been moving around a lot more than usual",
            _PHQ_OPTIONS,
        ),
        Item(
            9,
            "Thoughts that you would be better off dead or of hurting yourself in some way",
            _PHQ_OPTIONS,
            self_harm=True,
        ),
        Item(
            10,
            "If you checked off any problems, how difficult have these problems made it for you to do your work, "
            "take care of things at home, or get along with other people?",
            _forward("Not difficult at all", "Somewhat difficult", "Very difficult", "Extremely difficult"),
            scored=False,
        ),
    ),
    threshold=10,
    threshold_note="10 or more: Kroenke, Spitzer & Williams 2001 (moderate depression and above).",
    citation=(
        "Kroenke K, Spitzer RL, Williams JB. The PHQ-9: validity of a brief depression severity measure. "
        "J Gen Intern Med 2001;16(9):606-613."
    ),
    notice=(
        "Patient Health Questionnaire (PHQ-9). Developed by Drs. Robert L. Spitzer, Janet B.W. Williams, Kurt "
        "Kroenke and colleagues, with an educational grant from Pfizer Inc."
    ),
    licence="No permission required to reproduce, translate, display or distribute (phqscreeners.com).",
    bands=(
        Band(0, 4, "minimal"),
        Band(5, 9, "mild"),
        Band(10, 14, "moderate"),
        Band(15, 19, "moderately_severe"),
        Band(20, 27, "severe"),
    ),
    required_items=9,
)

INSTRUMENTS = {EPDS: EPDS_INSTRUMENT, PHQ9: PHQ9_INSTRUMENT}
CODE_CHOICES = [(EPDS, "EPDS"), (PHQ9, "PHQ-9")]
LANGUAGE_NOTE = (
    "English only in this phase. EPDS: English until a published, validated Urdu translation is sourced. "
    "PHQ-9: the official Urdu translation (phqscreeners.com) is to be transcribed, never re-translated."
)


class AnswerError(ValueError):
    pass


def check_answers(instrument: Instrument, answers) -> list[int]:
    """The chosen option index of each item, in item order: every required item
    answered, an optional unscored item allowed; anything else refused."""
    if not isinstance(answers, list | tuple):
        raise AnswerError("Send answers as a list: the chosen option's index for each question, in order.")
    count = len(answers)
    if count < instrument.required_items or count > len(instrument.items):
        if instrument.required_items == len(instrument.items):
            message = f"{instrument.short_name} needs exactly {instrument.required_items} answers."
        else:
            message = (
                f"{instrument.short_name} needs {instrument.required_items} answers (an optional answer to "
                f"question {len(instrument.items)} may follow)."
            )
        raise AnswerError(message)
    checked = []
    for item, value in zip(instrument.items, answers, strict=False):
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < len(item.options):
            raise AnswerError(f"Question {item.number}: choose an option index from 0 to {len(item.options) - 1}.")
        checked.append(value)
    return checked


def score(instrument: Instrument, answers: list[int]) -> tuple[int, int]:
    """(total score, self-harm item score): plain arithmetic on the answers."""
    total = 0
    self_harm = 0
    for item, index in zip(instrument.items, answers, strict=False):
        if not item.scored:
            continue
        value = item.score_of(index)
        total += value
        if item.self_harm:
            self_harm = value
    return total, self_harm


def interpretation(instrument: Instrument, total: int, self_harm: int) -> dict:
    """Computed on read (never stored): above the follow-up threshold, the
    severity band where the instrument has one, and the self-harm answer."""
    band = next((b.label for b in instrument.bands if b.low <= total <= b.high), None)
    return {
        "threshold": instrument.threshold,
        "above_threshold": total >= instrument.threshold,
        "severity_band": band,
        "self_harm_answered": self_harm > 0,
        "threshold_source": instrument.threshold_note,
        "note": "A screening result, not a diagnosis. Not reviewed by an obstetrician or a psychiatrist.",
    }


def payload(instrument: Instrument, *, with_scores: bool = True) -> dict:
    return {
        "code": instrument.code,
        "name": instrument.name,
        "short_name": instrument.short_name,
        "languages": list(instrument.languages),
        "language": "en",
        "instructions": instrument.instructions,
        "items": [
            {
                "number": item.number,
                "text": item.text,
                "scored": item.scored,
                "required": item.number <= instrument.required_items,
                "options": [
                    {"index": index, "text": option.text, **({"score": option.score} if with_scores else {})}
                    for index, option in enumerate(item.options)
                ],
            }
            for item in instrument.items
        ],
        "max_score": instrument.max_score,
        "threshold": instrument.threshold,
        "threshold_note": instrument.threshold_note,
        "citation": instrument.citation,
        "notice": instrument.notice,
        "licence": instrument.licence,
        "language_note": LANGUAGE_NOTE,
    }
