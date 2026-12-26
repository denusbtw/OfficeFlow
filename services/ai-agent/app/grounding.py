"""Checks a generated answer against the evidence it cites.

A valid citation only proves that the model named a chunk it was given. This module asks
whether the chunk says what the answer says. The checks are deterministic, so a wrong
figure is caught regardless of the model; they do not prove meaning. Verdicts:

- SUPPORTED     figures and most content words of the statement are in the evidence;
- WRONG_FIGURE  a number in the statement is in neither the evidence nor the question:
                the answer must not be shown;
- WEAK          the figures match but the wording has little in common with the evidence;
- OTHER_LANGUAGE the figures match and the statement is in another script than the
                evidence, so its wording cannot be compared.
"""

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from difflib import SequenceMatcher
from enum import StrEnum
from typing import Any

MIN_WORD_SUPPORT = 0.5
MIN_QUOTE_MATCH = 0.8

_WORD = re.compile(r"[^\W\d_]+(?:['’ʼ][^\W\d_]+)*", re.U)
_TOKEN = re.compile(r"\w+", re.U)
_REF = re.compile(r"\[\s*S\d+(?:\s*,\s*S\d+)*\s*\]")
# Thousands separated by a (non-breaking) space, or digits with inner , . and : parts.
# "-" and "/" separate numbers: 300-500 and 2026-12-25 are compared part by part.
_SPACES = " \u00a0\u202f"
_NUMBER = re.compile(rf"[1-9]\d{{0,2}}(?:[{_SPACES}]\d{{3}})+(?!\d)|\d+(?:[.,:]\d+)*")
_GROUPED = re.compile(r"[1-9]\d{0,2}(?:([.,])\d{3})(?:\1\d{3})*")
_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+(?=[^\W_])|\n+", re.U)

_NUMBER_WORDS = {
    word: str(value)
    for value, words in enumerate(
        (
            "one один одна одне одного одному однієї",
            "two два дві двох",
            "three три трьох",
            "four чотири чотирьох",
            "five п'ять п'яти",
            "six шість шести",
            "seven сім семи",
            "eight вісім восьми",
            "nine дев'ять дев'яти",
            "ten десять десяти",
        ),
        start=1,
    )
    for word in words.split()
}
_FUNCTION_WORDS = frozenset(
    """the and for are was were with from that this these those there which what when where who
    how does can may must not any all per you your our their have has will should into only
    than then also each other more less about after before over under
    для про або але щоб який яка яке які що як коли якщо при без від над під між вже ще так
    він вона воно вони його їх наш ваш цей ця ці той може можна треба потрібно має мають бути
    було були лише тільки також після перед""".split()
)


class Verdict(StrEnum):
    SUPPORTED = "SUPPORTED"
    WEAK = "WEAK"
    OTHER_LANGUAGE = "OTHER_LANGUAGE"
    WRONG_FIGURE = "WRONG_FIGURE"


@dataclass(frozen=True)
class Claim:
    text: str
    verdict: Verdict
    word_support: float
    unknown_figures: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "verdict": self.verdict.value,
            "word_support": self.word_support,
            "unknown_figures": list(self.unknown_figures),
        }


@dataclass(frozen=True)
class Grounding:
    claims: tuple[Claim, ...]

    @property
    def unknown_figures(self) -> list[str]:
        return sorted({f for c in self.claims for f in c.unknown_figures})

    @property
    def status(self) -> str:
        """The weakest verdict decides for the whole answer."""
        verdicts = {c.verdict for c in self.claims}
        if not verdicts or Verdict.WRONG_FIGURE in verdicts:
            return "REJECTED"
        if Verdict.WEAK in verdicts:
            return "PARTIAL"
        if Verdict.OTHER_LANGUAGE in verdicts:
            return "FIGURES_ONLY"
        return "SUPPORTED"

    def as_dict(self) -> dict[str, Any]:
        return {"status": self.status, "claims": [c.as_dict() for c in self.claims]}


def check_answer(answer: str, evidence: Iterable[str], question: str) -> Grounding:
    """Compare every sentence of `answer` with the cited evidence."""
    text = "\n".join(evidence)
    evidence_figures, evidence_stems = figures(text), _stems(text)
    asked_figures, asked_stems = figures(question), _stems(question)
    claims: list[Claim] = []
    for sentence in _sentences(answer):
        stated = figures(sentence)
        unknown = stated - evidence_figures
        # Repeating the question's own figure is fine next to a rule ("800 is over the
        # limit of 500"), but not alone: "yes, 800" would confirm something unproven.
        if unknown <= asked_figures and stated & evidence_figures:
            unknown = set()
        words = _stems(sentence)
        # Words of the question carry no claim of their own.
        own = words - (asked_stems - evidence_stems)
        support = round(len(own & evidence_stems) / len(own), 3) if own else 1.0
        claims.append(
            Claim(
                sentence,
                _verdict(unknown, support, sentence, text),
                support,
                tuple(sorted(unknown)),
            )
        )
    return Grounding(tuple(claims))


def _verdict(unknown: set[str], support: float, sentence: str, evidence: str) -> Verdict:
    if unknown:
        return Verdict.WRONG_FIGURE
    if support >= MIN_WORD_SUPPORT:
        return Verdict.SUPPORTED
    if _is_cyrillic(sentence) != _is_cyrillic(evidence):
        return Verdict.OTHER_LANGUAGE
    return Verdict.WEAK


def quote_is_verbatim(quote: str, source: str) -> bool:
    """True when `quote` was copied from `source`, allowing for lost markup and small cuts."""
    q, s = _TOKEN.findall(_plain(quote)), _TOKEN.findall(_plain(source))
    if not q or not figures(quote) <= figures(source):
        return False
    blocks = SequenceMatcher(None, s, q, autojunk=False).get_matching_blocks()
    # Stray one-word matches do not make a quote.
    matched = sum(b.size for b in blocks if b.size >= min(3, len(q)))
    return matched / len(q) >= MIN_QUOTE_MATCH


def figures(text: str) -> set[str]:
    """Numbers in a comparable form: "10 000" = "10,000" = "10000", "two" = "2"."""
    found = {_number(m[0]) for m in _NUMBER.finditer(_REF.sub(" ", text))}
    for word in _WORD.findall(_plain(text)):
        if value := _NUMBER_WORDS.get(word):
            found.add(value)
    return found


def _number(raw: str) -> str:
    value = re.sub(rf"[{_SPACES}]", "", raw)
    if _GROUPED.fullmatch(value):
        return re.sub(r"\D", "", value)
    if clock := re.fullmatch(r"(\d{1,2}):(\d{2})", value):
        hour, minute = clock.groups()
        return str(int(hour)) if minute == "00" else f"{int(hour)}:{minute}"
    if re.fullmatch(r"\d+[.,]\d{1,2}", value):
        whole, _, cents = value.replace(",", ".").partition(".")
        cents = cents.rstrip("0")
        return f"{int(whole)}.{cents}" if cents else str(int(whole))
    return str(int(value)) if value.isdigit() else value


def _sentences(text: str) -> list[str]:
    parts = (p.strip(" -*•\t") for p in _SENTENCE_END.split(_REF.sub("", text)))
    return [p for p in parts if _WORD.search(p) or _NUMBER.search(p)]


def _stems(text: str) -> set[str]:
    words = _WORD.findall(_plain(text))
    return {w[:5] for w in words if len(w) > 2 and w not in _FUNCTION_WORDS}


def _plain(text: str) -> str:
    return unicodedata.normalize("NFKC", text).lower().replace("’", "'").replace("ʼ", "'")


def _is_cyrillic(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return sum("Ѐ" <= c <= "ӿ" for c in letters) * 2 > len(letters)
