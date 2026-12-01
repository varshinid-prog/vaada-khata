"""Response language for the CURRENT request (a ContextVar, so concurrent calls never mix) and the lookup into the catalog.

  language unset (None)  -> legacy Hindi-English wording, kept only so the pre-existing tests and CLI demos still pass.
  language set           -> one of en-IN / hi-IN / te-IN / ta-IN / kn-IN. A code we do not support resolves to English, never to
                            Hinglish, so a wording from another language cannot leak into a conversation.
A missing translation is NEVER silently replaced by another language: t() returns the localized GENERIC_RETRY sentence, records
the key in `missing`, and the gateway reports `localization_error` in its response."""
import logging
from contextvars import ContextVar
from typing import List, Optional

from .catalog import CATALOG, MONTHS, ORDER

log = logging.getLogger("vaada.i18n")
language: ContextVar[Optional[str]] = ContextVar("vaada_response_language", default=None)
missing: ContextVar[Optional[List[str]]] = ContextVar("vaada_missing_translations", default=None)
SUPPORTED = ORDER


def resolve(requested: Optional[str]) -> Optional[str]:
    """'te-IN' / 'te-IN,en-IN' -> 'te-IN'; None/blank -> None (legacy); unsupported code -> 'en-IN'."""
    first = (requested or "").split(",")[0].strip()
    if not first:
        return None
    return first if first in ORDER else "en-IN"


def current() -> Optional[str]:
    return language.get()


def t(key: str, **params) -> str:
    lang = language.get() or "en-IN"
    row = CATALOG.get(key)
    text = row.get(lang) if row else None
    if text is None:
        log.error("missing translation key=%s lang=%s", key, lang)
        bucket = missing.get()
        if bucket is not None:
            bucket.append(f"{key}:{lang}")
        text = CATALOG["GENERIC_RETRY"][lang]
        params = {}
    try:
        return text.format(**params) if params else text
    except (KeyError, IndexError):
        log.error("bad placeholders key=%s lang=%s", key, lang)
        return CATALOG["GENERIC_RETRY"][lang]


def month_name(month: int) -> str:
    return MONTHS[language.get() or "en-IN"][month - 1]
