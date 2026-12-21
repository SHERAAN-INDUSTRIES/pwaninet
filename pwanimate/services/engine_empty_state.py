"""Engine-store conversation summaries for the personalized Spark empty state.

The native Spark Engine stores conversations in its own SQLite store behind
the authenticated ``/v0`` API; legacy ``PwanimateConversation`` rows do not
see them. This module reads the signed-in user's recent engine conversations
through the same delegated assertion path as the Spark engine proxy and
lazily summarizes eligible chats (cached by conversation id + modified time)
so the empty state personalizes from whichever store holds recent work.
"""

import logging
from datetime import datetime, timedelta, timezone as dt_timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from django.core.cache import cache
from django.utils import timezone as dj_timezone

from pwanimate.services.conversation_summary import (
    MESSAGE_WINDOW,
    MIN_USER_MESSAGES,
    SUMMARY_VERSION,
    summarize_engine_messages,
    validate_summary_payload,
)

logger = logging.getLogger(__name__)

ENGINE_LIST_LIMIT = 40
MAX_RESUMABLE_CHATS = 3
# Bound first-render latency: when no resumable chat has been found yet allow
# two summary attempts; once one is available spend at most one more per
# request (subsequent visits enrich suggestions progressively from cache).
ENGINE_SUMMARY_MAX_ATTEMPTS = 2
ENGINE_SUMMARY_MAX_NEW_WITH_RESULT = 1
ENGINE_SUMMARY_CACHE_SECONDS = 14 * 24 * 60 * 60
ENGINE_SUMMARY_FAILURE_CACHE_SECONDS = 5 * 60
ENGINE_HTTP_TIMEOUT = (2, 8)
MAX_MESSAGE_PAGES = 10
RECENT_WINDOW_DAYS = 14


def _parse_engine_time(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt_timezone.utc)
    return parsed


def _summary_cache_key(user: Any, conversation_id: str, modified_raw: str) -> str:
    return (
        f"pwaninet:spark:engine_empty_state_summary:"
        f"{getattr(user, 'pk', 'anon')}:{conversation_id}:{modified_raw}:"
        f"v{SUMMARY_VERSION}"
    )


def _cache_get(key: str) -> Any:
    try:
        return cache.get(key)
    except Exception:  # pragma: no cover - cache outage must not break home
        logger.info("Engine empty-state summary cache read failed", exc_info=True)
        return None


def _cache_set(key: str, value: Any, timeout: int) -> None:
    try:
        cache.set(key, value, timeout)
    except Exception:  # pragma: no cover - cache outage must not break home
        logger.info("Engine empty-state summary cache write failed", exc_info=True)


def _engine_get(
    request: Any,
    path: str,
    params: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """GET a JSON document from the Spark Engine using the user's assertion."""
    from pwanimate.api import spark_engine as proxy

    if not proxy._engine_enabled():
        return None
    try:
        headers = proxy._assertion_headers(request)
    except Exception:
        logger.info("Spark engine empty-state assertion unavailable", exc_info=True)
        return None

    headers = {
        **headers,
        "Accept": "application/json",
        "Accept-Encoding": "identity",
    }
    url = f"{proxy._engine_base()}/{path.lstrip('/')}"
    try:
        response = proxy._ENGINE_SESSION.get(
            url,
            headers=headers,
            params=params,
            timeout=ENGINE_HTTP_TIMEOUT,
        )
        if response.status_code != 200:
            logger.info(
                "Spark engine empty-state read %s returned %s",
                path, response.status_code,
            )
            return None
        payload = response.json()
    except Exception:
        logger.warning(
            "Spark engine empty-state read failed for %s", path, exc_info=True,
        )
        return None
    return payload if isinstance(payload, dict) else None


def _load_engine_messages(
    request: Any,
    conversation_id: str,
    message_count: int,
) -> Optional[List[Any]]:
    """Load the last MESSAGE_WINDOW non-narration turns from an engine chat."""
    safe_id = quote(str(conversation_id), safe="")
    path = f"v0/conversations/{safe_id}/messages"
    # messageCount excludes narration rows, while the store slices the full
    # array. Starting at messageCount - MESSAGE_WINDOW never starts after the
    # tail; following ``next`` pages reaches the actual end if narrations add
    # extra rows.
    offset = max(0, message_count - MESSAGE_WINDOW)
    turns: List[Any] = []
    has_more = False
    for _ in range(MAX_MESSAGE_PAGES):
        page = _engine_get(request, path, {"limit": 100, "offset": offset})
        if not isinstance(page, dict):
            return None
        items = page.get("items")
        if not isinstance(items, list):
            return None
        for item in items:
            if not isinstance(item, dict):
                continue
            role = item.get("role")
            text = item.get("text")
            if role not in ("user", "assistant"):
                continue
            if not isinstance(text, str) or not text.strip():
                continue
            turns.append(SimpleNamespace(role=role, content=text))
        next_offset = page.get("next")
        if not isinstance(next_offset, int) or next_offset <= offset:
            has_more = False
            break
        offset = next_offset
        has_more = True
    if has_more:
        # We cannot confirm the actual tail without another page; skip this
        # conversation rather than summarizing an arbitrary earlier slice.
        logger.info(
            "Spark engine empty-state message page cap reached for %s",
            conversation_id,
        )
        return None
    return turns[-MESSAGE_WINDOW:]


def fetch_recent_engine_chats(
    request: Any,
    user: Any,
    *,
    now: Optional[datetime] = None,
    gateway: Any = None,
) -> List[Any]:
    """Return resumable recent engine conversations shaped for empty_state."""
    now = now or dj_timezone.now()
    cutoff = now - timedelta(days=RECENT_WINDOW_DAYS)
    listing = _engine_get(
        request,
        "v0/conversations",
        {"limit": ENGINE_LIST_LIMIT, "offset": 0},
    )
    if not isinstance(listing, dict):
        return []
    items = listing.get("items")
    if not isinstance(items, list):
        return []

    chats: List[Any] = []
    attempts = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        conversation_id = str(item.get("id") or "").strip()
        modified_raw = item.get("modifiedAt")
        modified_at = _parse_engine_time(modified_raw)
        if not conversation_id or modified_at is None:
            continue
        if modified_at < cutoff:
            # Engine list is newest-first; everything after is older.
            break
        if item.get("status") == "active":
            continue

        cache_key = _summary_cache_key(
            user, conversation_id, str(modified_raw or ""),
        )
        summary = _cache_get(cache_key)
        if isinstance(summary, dict):
            summary = validate_summary_payload(summary)
        else:
            summary = None

        if summary is None:
            # A cached generation failure is a validated non-resumable payload
            # and is skipped above without re-reading messages. Its short TTL
            # (or a changed modifiedAt key) lets later visits retry.
            if chats and attempts >= ENGINE_SUMMARY_MAX_NEW_WITH_RESULT:
                continue
            if attempts >= ENGINE_SUMMARY_MAX_ATTEMPTS:
                continue
            try:
                message_count = int(item.get("messageCount") or 0)
            except (TypeError, ValueError):
                message_count = 0
            if message_count < MIN_USER_MESSAGES:
                continue

            turns = _load_engine_messages(
                request, conversation_id, message_count,
            )
            if turns is None:
                continue
            user_messages = sum(
                1 for turn in turns if getattr(turn, "role", "") == "user"
            )
            if user_messages >= MIN_USER_MESSAGES:
                attempts += 1
            summary = summarize_engine_messages(
                turns, gateway=gateway, label=conversation_id,
            )
            if summary is None:
                _cache_set(cache_key, {
                    "topic": "", "gist": "", "suggestions": [],
                    "resumable": False,
                }, ENGINE_SUMMARY_FAILURE_CACHE_SECONDS)
                continue
            _cache_set(cache_key, summary, ENGINE_SUMMARY_CACHE_SECONDS)
            summary = validate_summary_payload(summary)

        if not summary or not summary.get("resumable"):
            continue
        chats.append(SimpleNamespace(
            id=conversation_id,
            topic=summary["topic"],
            gist=summary["gist"],
            suggestions=list(summary["suggestions"]),
            resumable=True,
            last_message_at=modified_at,
            updated_at=modified_at,
        ))
        if len(chats) >= MAX_RESUMABLE_CHATS:
            break
    return chats
