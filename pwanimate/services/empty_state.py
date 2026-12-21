"""
Personalized Spark empty state.

Selects greeting / headline / subline / continue-target / suggestions for the
Spark home screen from the wording bank (`empty_state_wording.v1.json`) and
the student's own recent conversation summaries.

`build_empty_state` is a pure function: all inputs are passed in, all output
is JSON-serializable, and every rendered line is validated before it can
reach the client. Invalid or missing data falls back to the starter state —
the screen must never show broken text.
"""

import hashlib
import json
import logging
import random
import re
from datetime import datetime, timedelta, timezone as dt_timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger(__name__)

WORDING_PATH = Path(__file__).with_name("empty_state_wording.v1.json")
WORDING_VERSION = 1
LOCALE = "en"

RECENT_WINDOW_DAYS = 14
TOPIC_MAX_WORDS = 4
SUGGESTION_MAX_CHARS = 60
MAX_RENDERED_CHARS = 240

_TIME_BUCKETS = ("morning", "afternoon", "evening", "night")

_bank_cache: Optional[Dict[str, Any]] = None


def load_wording_bank() -> Dict[str, Any]:
    """Load and cache the versioned wording bank for the default locale."""
    global _bank_cache
    if _bank_cache is None:
        with WORDING_PATH.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        if payload.get("version") != WORDING_VERSION:
            raise ValueError(f"Unsupported empty-state wording version {payload.get('version')}")
        _bank_cache = payload["locales"][LOCALE]
    return _bank_cache


def time_of_day(local_dt: datetime) -> str:
    """Bucket a local datetime: morning 05-11, afternoon 12-16, evening 17-20, night else."""
    hour = local_dt.hour
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 17:
        return "afternoon"
    if 17 <= hour < 21:
        return "evening"
    return "night"


def when_phrase(hours: float, bank: Optional[Dict[str, Any]] = None) -> str:
    """Relative 'when' phrase for hours since the last message."""
    when = (bank or load_wording_bank())["when"]
    if hours < 3:
        return when["under_3h"]
    if hours < 12:
        return when["under_12h"]
    if hours < 20:
        return when["under_20h"]
    if hours < 30:
        return when["under_30h"]
    return when["older"]


def _local_now(now: datetime, timezone_name: Optional[str]) -> datetime:
    try:
        tz = ZoneInfo(timezone_name) if timezone_name else dt_timezone.utc
    except (ZoneInfoNotFoundError, ValueError):
        tz = dt_timezone.utc
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt_timezone.utc)
    return now.astimezone(tz)


def _display_name(user: Any) -> str:
    """Best-effort student display name; locale-safe (no braces, capped length)."""
    name = ""
    prefs = getattr(user, "pwanimate_preferences", None)
    nickname = getattr(prefs, "nickname", "") or ""
    if nickname.strip():
        name = nickname.strip()
    else:
        first = (getattr(user, "first_name", "") or "").strip()
        last = (getattr(user, "last_name", "") or "").strip()
        full = f"{first} {last}".strip()
        name = full or (getattr(user, "username", "") or "").strip()
    name = re.sub(r"[{}]", "", name)
    name = re.sub(r"\s+", " ", name).strip()[:50]
    return name or "there"


def _normalize_topic(topic: Any) -> str:
    return re.sub(r"\s+", " ", str(topic or "").strip().lower())


def _valid_chat_summary(chat: Any) -> bool:
    """A chat contributes to the empty state only with a clean stored summary."""
    if not getattr(chat, "resumable", False):
        return False
    topic = str(getattr(chat, "topic", "") or "").strip()
    gist = str(getattr(chat, "gist", "") or "").strip()
    if not topic or not gist:
        return False
    if len(topic.split()) > TOPIC_MAX_WORDS or '"' in topic or "!" in topic:
        return False
    if len(gist.split()) > 12 or '"' in gist or "!" in gist:
        return False
    return True


def _recent_resumable_chats(chats: Iterable[Any], now: datetime) -> List[Any]:
    """Filter to resumable chats active within the recency window; merge duplicate topics."""
    cutoff = now - timedelta(days=RECENT_WINDOW_DAYS)
    merged: Dict[str, Any] = {}
    merged_at: Dict[str, Any] = {}
    for chat in chats:
        if not _valid_chat_summary(chat):
            continue
        last_at = getattr(chat, "last_message_at", None) or getattr(chat, "updated_at", None)
        if last_at is None or last_at < cutoff:
            continue
        key = _normalize_topic(getattr(chat, "topic", ""))
        existing_at = merged_at.get(key)
        if existing_at is None or last_at > existing_at:
            merged[key] = chat
            merged_at[key] = last_at
    return sorted(
        merged.values(),
        key=lambda c: getattr(c, "last_message_at", None) or getattr(c, "updated_at", None) or now,
        reverse=True,
    )


def _render(template: str, mapping: Dict[str, str]) -> str:
    out = template
    for key, value in mapping.items():
        out = out.replace("{" + key + "}", value)
    return out


def _pick_line(rng: random.Random, lines: List[Dict[str, str]], exclude_ids: set) -> Optional[Dict[str, str]]:
    """Pick a bank line deterministically, preferring ids not shown last visit."""
    fresh = [line for line in lines if line.get("id") not in exclude_ids]
    pool = fresh or lines
    if not pool:
        return None
    return rng.choice(pool)


def _build_seed(seed: Any) -> int:
    return int(hashlib.sha256(str(seed).encode("utf-8")).hexdigest()[:16], 16)


def _starters_payload(bank: Dict[str, Any], bucket: str, name: str, rng: random.Random,
                      exclude_ids: set, line_ids: List[str]) -> Dict[str, Any]:
    greeting_line = _pick_line(rng, bank["greetings"].get(bucket, []), exclude_ids)
    greeting = _render(greeting_line["text"], {"n": name}) if greeting_line else bank["fallback"]["greeting"].format(n=name)
    if greeting_line:
        line_ids.append(greeting_line["id"])
    starters = bank["starters"]
    suggestions = [
        {"text": item["text"], "conversation_id": None, "line_id": item.get("id")}
        for item in starters.get("suggestions", [])[:3]
    ]
    for item in suggestions:
        if item.get("line_id"):
            line_ids.append(item["line_id"])
    return {
        "mode": "starters",
        "greeting": greeting,
        "headline": starters["headline"],
        "subline": starters["subline"],
        "continue_chat_id": None,
        "topic": None,
        "suggestions": suggestions,
        "line_ids": line_ids,
    }


def build_empty_state(
    *,
    user: Any,
    chats: Iterable[Any],
    now: datetime,
    timezone_name: Optional[str] = None,
    last_shown_ids: Optional[Iterable[str]] = None,
    seed: Any = "",
    locale: str = LOCALE,
) -> Dict[str, Any]:
    """
    Build the personalized empty-state payload.

    Args:
        user: Authenticated user (display name + pk used for seed fallback).
        chats: Iterable of conversation-like objects exposing resumable, topic,
               gist, suggestions, id, and last_message_at (or updated_at).
        now: Current aware datetime (UTC expected).
        timezone_name: IANA timezone of the student; invalid values fall back to UTC.
        last_shown_ids: Wording-bank line ids shown on the previous visit.
        seed: Deterministic selection seed (caller mixes user id + local date + visits).

    Returns:
        JSON-serializable dict consumed by the Spark empty-state component.
    """
    bank = load_wording_bank()
    exclude_ids = set(last_shown_ids or [])
    name = _display_name(user)
    local_now = _local_now(now, timezone_name)
    bucket = time_of_day(local_now)
    rng = random.Random(_build_seed(seed if seed else getattr(user, "pk", "anon")))
    line_ids: List[str] = []

    recent = _recent_resumable_chats(chats, now)
    if not recent:
        return _starters_payload(bank, bucket, name, rng, exclude_ids, line_ids)

    top = recent[0]
    top_last_at = getattr(top, "last_message_at", None) or getattr(top, "updated_at", None) or now
    hours_idle = hours_idle_fallback(top_last_at, now)

    weekday_name = local_now.strftime("%A")
    gist_text = str(getattr(top, "gist", "")).strip()
    # The gist always lands mid-sentence after "You were" — decapitalize so
    # "Planning ..." does not render as "You were Planning ...".
    if gist_text:
        gist_text = gist_text[0].lower() + gist_text[1:]
    mapping = {
        "n": name,
        "t": str(getattr(top, "topic", "")).strip(),
        "g": gist_text,
        "w": when_phrase(hours_idle, bank),
        "W": when_phrase(hours_idle, bank).capitalize(),
        "Weekday": weekday_name,
        "weekday": weekday_name.lower(),
    }

    try:
        greeting_line = _pick_line(rng, bank["greetings"].get(bucket, []), exclude_ids)
        if not greeting_line:
            raise ValueError("empty greeting pool")
        greeting = _render(greeting_line["text"], mapping)

        headline_pool = list(bank["headlines"].get(bucket, []))
        if local_now.weekday() >= 5:
            headline_pool += bank.get("headline_extras", {}).get("weekend", [])
        if hours_idle >= 24:
            headline_pool += bank.get("headline_extras", {}).get("idle_24h", [])
        headline_line = _pick_line(rng, headline_pool, exclude_ids)
        if not headline_line:
            raise ValueError("empty headline pool")
        headline = _render(headline_line["text"], mapping)

        subline_line = _pick_line(rng, bank["sublines"], exclude_ids)
        if not subline_line:
            raise ValueError("empty subline pool")
        subline = _render(subline_line["text"], mapping)

        rendered = {"greeting": greeting, "headline": headline, "subline": subline}
        for field, text in rendered.items():
            if not text or len(text) > MAX_RENDERED_CHARS or "{" in text or "}" in text:
                raise ValueError(f"invalid rendered {field}")

        # Suggestions: first action from the top chat, then one each from the
        # next most recent distinct topics, capped at 3.
        suggestions: List[Dict[str, Any]] = []
        seen_topics = set()
        for chat in recent:
            if len(suggestions) >= 3:
                break
            topic_key = _normalize_topic(getattr(chat, "topic", ""))
            if topic_key in seen_topics:
                continue
            seen_topics.add(topic_key)
            for item in getattr(chat, "suggestions", None) or []:
                text = str(item or "").strip()
                if not text or len(text) > SUGGESTION_MAX_CHARS or '"' in text or "!" in text:
                    continue
                suggestions.append({
                    "text": text,
                    "conversation_id": str(getattr(chat, "id", "") or "") or None,
                })
                break

        if not suggestions:
            raise ValueError("no usable suggestions")

        line_ids = [greeting_line["id"], headline_line["id"], subline_line["id"]]
        return {
            "mode": "personalized",
            "greeting": greeting,
            "headline": headline,
            "subline": subline,
            "continue_chat_id": str(getattr(top, "id", "") or "") or None,
            "topic": mapping["t"],
            "suggestions": suggestions[:3],
            "line_ids": line_ids,
        }
    except Exception:
        logger.warning("Empty-state personalized build failed; serving starters", exc_info=True)
        return _starters_payload(bank, bucket, name, rng, exclude_ids, [])


def hours_idle_fallback(last_at: datetime, now: datetime) -> float:
    if last_at.tzinfo is None:
        last_at = last_at.replace(tzinfo=dt_timezone.utc)
    return max(0.0, (now - last_at).total_seconds() / 3600.0)


EMPTY_STATE_CACHE_TTL_SECONDS = 120
EMPTY_STATE_CHAT_LIMIT = 40


def _fallback_payload(name: str) -> Dict[str, Any]:
    """Last-resort payload if the wording bank itself is unavailable."""
    return {
        "mode": "starters",
        "greeting": f"Hey {name}.",
        "headline": "What are we working on?",
        "subline": "Ask anything, or start with one of these.",
        "continue_chat_id": None,
        "topic": None,
        "suggestions": [
            {"text": "Explain a concept step by step", "conversation_id": None},
            {"text": "Quiz me on something I'm learning", "conversation_id": None},
            {"text": "Plan my week around my deadlines", "conversation_id": None},
        ],
        "line_ids": [],
    }


def get_empty_state_payload(user: Any, timezone_name: Optional[str] = None,
                            now: Optional[datetime] = None,
                            engine_request: Any = None) -> Dict[str, Any]:
    """
    Serve the empty-state payload for an authenticated user.

    Handles preference gating, the 14-day resumable-chat fetch, the brief
    per-user/day cache, and persistence of the no-repeat line ids and the
    visit counter that feeds the deterministic seed.
    """
    from django.core.cache import cache
    from django.db.models import Max
    from django.utils import timezone as dj_timezone

    from pwanimate.models import PwanimateConversation
    from pwanimate.services.preferences import PwanimatePreferenceService

    now = now or dj_timezone.now()
    local_now = _local_now(now, timezone_name)
    local_date = local_now.date().isoformat()
    cache_key = f"pwaninet:spark:empty_state:{getattr(user, 'pk', 'anon')}:{local_date}"

    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    try:
        prefs = PwanimatePreferenceService.get_or_create_preferences(user)
        name = _display_name(user)
        last_shown = list(getattr(prefs, "empty_state_last_shown", None) or [])
        visit_count = int(getattr(prefs, "empty_state_visit_count", 0) or 0)
        seed = f"{getattr(user, 'pk', 'anon')}:{local_date}:{visit_count}"

        if getattr(prefs, "personalize_home", True):
            conversations = list(
                PwanimateConversation.objects
                .filter(user=user)
                .annotate(last_message_at=Max("messages__created_at"))
                .order_by("-last_message_at")[:EMPTY_STATE_CHAT_LIMIT]
            )
            # Native Spark Engine conversations live in the engine store, not
            # legacy PwanimateConversation rows. Read them through the engine
            # gateway when this request has an authenticated session.
            if engine_request is not None:
                try:
                    from pwanimate.services.engine_empty_state import (
                        fetch_recent_engine_chats,
                    )
                    conversations.extend(fetch_recent_engine_chats(
                        engine_request, user, now=now,
                    ))
                except Exception:
                    logger.warning(
                        "Engine empty-state conversation fetch failed; "
                        "continuing with legacy chats",
                        exc_info=True,
                    )
        else:
            conversations = []

        payload = build_empty_state(
            user=user,
            chats=conversations,
            now=now,
            timezone_name=timezone_name,
            last_shown_ids=last_shown,
            seed=seed,
        )

        prefs.empty_state_last_shown = list(payload.get("line_ids") or [])[:20]
        prefs.empty_state_visit_count = visit_count + 1
        prefs.save(update_fields=[
            "empty_state_last_shown", "empty_state_visit_count", "updated_at",
        ])
    except Exception:
        logger.warning("Empty-state payload build failed; serving fallback", exc_info=True)
        payload = _fallback_payload(_display_name(user))

    try:
        cache.set(cache_key, payload, EMPTY_STATE_CACHE_TTL_SECONDS)
    except Exception:
        pass
    return payload
