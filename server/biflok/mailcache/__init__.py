"""Local mail cache: store, sync worker and the fast cached-search helpers.

The package re-exports the constants and store helpers the console API and tests use, and
the background sync entry points :func:`run` and :func:`tick`.
"""

from __future__ import annotations

from .store import (
    CACHE_BATCH_SIZE,
    CACHE_BUSY_DELAY_SECONDS,
    CACHE_MONTH_CHOICES,
    CACHE_TICK_SECONDS,
    DEFAULT_CACHE_MONTHS,
    MAX_CACHE_BODY_CHARS,
    PREFERENCE_KEY,
    accounts_to_sync,
    cached_uids,
    get_cache_months,
    months_cutoff,
    prune_person_cache,
    replace_folder_cache,
    search_cached_messages,
    set_cache_months,
    update_cached_unread,
    valid_months,
)
from .sync import run, sync_folder, tick

__all__ = [
    "CACHE_BATCH_SIZE",
    "CACHE_BUSY_DELAY_SECONDS",
    "CACHE_MONTH_CHOICES",
    "CACHE_TICK_SECONDS",
    "DEFAULT_CACHE_MONTHS",
    "MAX_CACHE_BODY_CHARS",
    "PREFERENCE_KEY",
    "accounts_to_sync",
    "cached_uids",
    "get_cache_months",
    "months_cutoff",
    "prune_person_cache",
    "replace_folder_cache",
    "run",
    "search_cached_messages",
    "set_cache_months",
    "sync_folder",
    "tick",
    "update_cached_unread",
    "valid_months",
]
