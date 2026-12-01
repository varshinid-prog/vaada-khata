"""Localized wording for the ledger answers the adapter writes itself (balance, history, read-only errors).

Thin bridge to the central catalog (dialogue/catalog.py). The language is the CURRENT call's `dialogue.i18n.language`, set by
the gateway; None keeps the legacy Hindi-English wording so existing tests and demos are unchanged."""
from typing import Optional

from dialogue import i18n


def active() -> bool:
    return i18n.current() is not None


def say(key: str, **params) -> Optional[str]:
    """The catalog sentence in the current language, or None when no language is set (caller keeps the legacy sentence)."""
    return i18n.t(key, **params) if active() else None
