"""Server-side texts in the languages of the web app.

A text carries both languages next to each other where it is written, so a
module owns its own wording and cannot add one language and forget the other.
It is rendered for a reader: their own language if they chose one, otherwise
the organization's.
"""

from typing import Any

LOCALES = ("en", "uk")
DEFAULT_LOCALE = "en"


def resolve(*candidates: str | None) -> str:
    """The first supported language among the candidates ("uk-UA" counts as "uk")."""
    for c in candidates:
        lang = (c or "").split("-")[0].lower()
        if lang in LOCALES:
            return lang
    return DEFAULT_LOCALE


class T:
    """A text in every supported language, with named placeholders. Arguments are
    data: braces inside a user's title are never interpreted. An argument may be
    another T."""

    def __init__(self, en: str, uk: str, **args: Any) -> None:
        self._templates = {"en": en, "uk": uk}
        self._args = args

    def render(self, locale: str | None) -> str:
        lang = resolve(locale)
        return self._templates[lang].format(**{k: render(v, lang) for k, v in self._args.items()})

    def __repr__(self) -> str:
        return f"T({self.render(DEFAULT_LOCALE)!r})"


def render(value: Any, locale: str | None) -> str:
    return value.render(locale) if isinstance(value, T) else str(value)
