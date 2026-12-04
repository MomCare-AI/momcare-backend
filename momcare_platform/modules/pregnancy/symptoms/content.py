"""Danger-sign wording as overridable content (Phase 20, design A4/X10).

What a platform admin may change, with approval: a sign's **label** in English
and Urdu (key = the sign's code), and the **advice** lines she reads after a
report (keys ``advice-emergency``, ``advice-urgent``, ``advice-none``,
``newborn-advice-emergency``, ``newborn-advice-urgent``).

What never changes here (``locked_fields``; a version that names one is
refused): a sign's **code**, its **severity** (which alert level a report
raises), its **source** and its **phases**. Those are clinical rules in
``catalogue.py`` (design P5/X10): rewording cannot turn an emergency sign into
an urgent one. The override changes only what *she* reads -- her catalogue, her
report's answer and the notice in her feed. The alert's reason (staff screens
and the locked alert emails) keeps the code's label.
"""

from __future__ import annotations

from momcare_platform.core.content.models import KIND_DANGER_SIGN
from momcare_platform.core.content.registry import Checker, ContentKind, KeyRefused, register
from momcare_platform.modules.pregnancy.symptoms import catalogue

LABEL_FIELDS = ("label_en", "label_ur")
ADVICE_FIELDS = ("text_en", "text_ur")
LOCKED = ("code", "severity", "source", "phases")

# advice key -> (table, severity)
ADVICE_KEYS = {
    "advice-emergency": ("advice", catalogue.SEVERITY_EMERGENCY),
    "advice-urgent": ("advice", catalogue.SEVERITY_URGENT),
    "advice-none": ("advice", catalogue.SEVERITY_NONE),
    "newborn-advice-emergency": ("newborn", catalogue.SEVERITY_EMERGENCY),
    "newborn-advice-urgent": ("newborn", catalogue.SEVERITY_URGENT),
}


def _advice_table(name: str) -> dict:
    return catalogue.NEWBORN_ADVICE if name == "newborn" else catalogue.ADVICE


class DangerSignTextKind(ContentKind):
    code = KIND_DANGER_SIGN
    label = "Danger-sign wording"
    description = (
        "The label of each danger sign and the advice she reads after reporting, in English and Urdu. "
        "Codes, severities, sources and phases are clinical rules and locked."
    )
    fields = LABEL_FIELDS + ADVICE_FIELDS
    locked_fields = LOCKED

    def keys(self) -> list[dict]:
        rows = [
            {
                "key": sign.code,
                "label": sign.label_en,
                "has_default": True,
                "severity": sign.severity,
                "phases": list(sign.phases),
            }
            for sign in catalogue.DANGER_SIGNS
        ]
        rows += [
            {"key": key, "label": f"Advice after a report ({table}, {severity})", "has_default": True}
            for key, (table, severity) in ADVICE_KEYS.items()
        ]
        return rows

    def check_key(self, key: str) -> None:
        if key not in catalogue.SIGNS_BY_CODE and key not in ADVICE_KEYS:
            raise KeyRefused("unknown_key", f"There is no danger sign or advice line called '{key}'.")

    def default(self, key: str) -> dict | None:
        sign = catalogue.SIGNS_BY_CODE.get(key)
        if sign is not None:
            return {"label_en": sign.label_en, "label_ur": sign.label_ur}
        if key in ADVICE_KEYS:
            table, severity = ADVICE_KEYS[key]
            text = _advice_table(table)[severity]
            return {"text_en": text["en"], "text_ur": text["ur"]}
        return None

    def validate(self, payload, key: str, *, at_read: bool = False) -> dict:
        is_sign = key in catalogue.SIGNS_BY_CODE
        checker = Checker(payload, LABEL_FIELDS if is_sign else ADVICE_FIELDS, LOCKED)
        if is_sign:
            checker.text("label_en", max_length=120, single_line=True)
            checker.text("label_ur", max_length=120, single_line=True)
        else:
            checker.text("text_en", max_length=400)
            checker.text("text_ur", max_length=400)
        return checker.done()

    def preview(self, payload: dict, key: str, *, language: str | None = None, request=None) -> dict:
        sign = catalogue.SIGNS_BY_CODE.get(key)
        if sign is not None:
            return {**sign.as_dict(), **payload}
        return {"key": key, "en": payload["text_en"], "ur": payload["text_ur"]}


def display_texts() -> dict[str, dict]:
    """Every overridable key's effective wording (published override or code
    default). Two queries' worth of work at most; call once per request."""
    from momcare_platform.core.content.services import resolve_all  # noqa: PLC0415

    return resolve_all(KIND_DANGER_SIGN)


def display() -> catalogue.Display:
    """What she reads now: labels and advice with the published overrides.
    Call once per request (one or two queries)."""
    texts = display_texts()
    labels = {
        code: (texts[code]["label_en"], texts[code]["label_ur"])
        for code in catalogue.SIGNS_BY_CODE
        if code in texts and "label_en" in texts[code]
    }
    advice = {severity: dict(lines) for severity, lines in catalogue.ADVICE.items()}
    newborn = {severity: dict(lines) for severity, lines in catalogue.NEWBORN_ADVICE.items()}
    for key, (table, severity) in ADVICE_KEYS.items():
        override = texts.get(key)
        if override and "text_en" in override:
            (newborn if table == "newborn" else advice)[severity] = {
                "en": override["text_en"],
                "ur": override["text_ur"],
            }
    return catalogue.Display(labels=labels, advice=advice, newborn_advice=newborn)


def register_kinds() -> None:
    register(DangerSignTextKind())
