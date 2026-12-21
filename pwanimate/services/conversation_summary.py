"""
Conversation summary generation for the personalized Spark empty state.

Summarizes a conversation's last ~20 messages into the structured fields
(topic / gist / suggestions / resumable) stored on PwanimateConversation.
Uses the shared AI Gateway so provider fallback, quota tracking and error
normalization stay identical to the rest of Spark.
"""

import json
import logging
import re
from typing import Any, Dict, List, Optional

from django.utils import timezone

from pwanimate.ai.gateway.gateway import AIGateway
from pwanimate.ai.gateway.types import ChatMessage, LLMRequest
from pwanimate.models import PwanimateConversation, PwanimateMessage

logger = logging.getLogger(__name__)

SUMMARY_VERSION = 1
MESSAGE_WINDOW = 20
MIN_USER_MESSAGES = 3
TOPIC_MAX_WORDS = 4
GIST_MAX_WORDS = 10
SUGGESTION_MAX_CHARS = 60
MAX_FIELD_CHARS = 200

_FORBIDDEN_CHARS = ('"', "!", "“", "”", "„", "‟")
_PREPOSITIONS = {
    "about", "above", "across", "after", "against", "along", "among",
    "around", "at", "before", "behind", "below", "beneath", "beside",
    "between", "by", "during", "for", "from", "in", "inside", "into",
    "near", "of", "off", "on", "onto", "out", "outside", "over", "past",
    "through", "throughout", "to", "toward", "towards", "under", "underneath",
    "until", "up", "upon", "with", "within", "without",
}

_SYSTEM_INSTRUCTION = (
    "You summarize study chats for a study assistant's home screen. "
    "Respond ONLY with a single valid JSON object."
)

_PROMPT_TEMPLATE = """Summarize this study chat for a home-screen recap.

Rules:
- Write in the same language as the chat.
- No quotation marks, no exclamation marks, no emojis.
- topic: max 4 words, a subject or project, never "Chat" or "Question".
- gist: starts with a verb ending in "-ing" or a preposition phrase, max 10 words, must read naturally after "You were".
- suggestions: 2 or 3 actions that move the work forward, starting with a verb, max 60 characters, may reference real things from the chat (for example topics the student got wrong).
- resumable: false for greetings, small talk, chats with fewer than 3 user messages, or when no clear topic exists.

Chat transcript (oldest first):
{transcript}

Return ONLY a JSON object of the form:
{{"topic": "...", "gist": "...", "suggestions": ["...", "..."], "resumable": true}}"""


def _parse_json_object(text: str) -> Optional[Dict[str, Any]]:
    """Extract the first JSON object from model output; None when unparseable."""
    if not text:
        return None
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end <= start:
            return None
        cleaned = cleaned[start:end + 1]
    try:
        parsed = json.loads(cleaned)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _clean_text(value: Any, max_chars: int = MAX_FIELD_CHARS) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", value.strip())[:max_chars]


def _has_forbidden_chars(value: Any) -> bool:
    return isinstance(value, str) and any(char in value for char in _FORBIDDEN_CHARS)


def validate_summary_payload(data: Any) -> Optional[Dict[str, Any]]:
    """
    Validate a raw summary payload against the storage contract.

    Returns a normalized dict {topic, gist, suggestions, resumable} or None
    when the payload is invalid — invalid copy is never stored.
    """
    if not isinstance(data, dict):
        return None
    allowed = {"topic", "gist", "suggestions", "resumable"}
    if set(data.keys()) - allowed:
        return None
    resumable = data.get("resumable")
    if not isinstance(resumable, bool):
        return None

    raw_topic = data.get("topic")
    raw_gist = data.get("gist")
    if _has_forbidden_chars(raw_topic) or _has_forbidden_chars(raw_gist):
        return None
    if isinstance(raw_topic, str) and len(raw_topic.strip()) > 120:
        return None
    if isinstance(raw_gist, str) and len(raw_gist.strip()) > 200:
        return None
    topic = _clean_text(raw_topic, 120)
    gist = _clean_text(raw_gist, 200)
    if not resumable:
        # Non-resumable chats still record that they were evaluated.
        return {"topic": "", "gist": "", "suggestions": [], "resumable": False}

    if not topic or len(topic.split()) > TOPIC_MAX_WORDS or len(topic) > 120:
        return None
    if not gist or len(gist.split()) > GIST_MAX_WORDS or len(gist) > 200:
        return None
    first_word = gist.split()[0].lower().strip(".,;:()")
    if not (first_word.endswith("ing") or first_word in _PREPOSITIONS):
        return None

    raw_suggestions = data.get("suggestions")
    if not isinstance(raw_suggestions, list):
        return None
    suggestions: List[str] = []
    for item in raw_suggestions[:3]:
        if _has_forbidden_chars(item):
            return None
        if isinstance(item, str) and len(item.strip()) > SUGGESTION_MAX_CHARS:
            return None
        text = _clean_text(item, SUGGESTION_MAX_CHARS)
        if not text or len(text) > SUGGESTION_MAX_CHARS:
            return None
        if not text[0].isalpha():
            return None
        suggestions.append(text)
    if not 2 <= len(suggestions) <= 3:
        return None

    return {"topic": topic, "gist": gist, "suggestions": suggestions, "resumable": True}


def _transcript(messages: List[PwanimateMessage]) -> str:
    lines = []
    for message in messages:
        role = "Student" if message.role == "user" else "Spark"
        content = (message.content or "").strip()
        if content:
            lines.append(f"{role}: {content[:600]}")
    return "\n".join(lines)[-12000:]


def _generate_summary(
    messages: List[Any],
    gateway: Optional[AIGateway],
    label: Any,
) -> Optional[Dict[str, Any]]:
    """Run the summary prompt against a validated transcript; None on failure."""
    ai_gateway = gateway or AIGateway()
    transcript = _transcript(messages)
    prompt = _PROMPT_TEMPLATE.format(transcript=transcript)

    for attempt in range(2):
        try:
            response = ai_gateway.generate(LLMRequest(
                task="conversational",
                messages=[ChatMessage(role="user", content=prompt)],
                system_instruction=_SYSTEM_INSTRUCTION,
                temperature=0.2,
                # Reasoning-capable fallback models need room for hidden
                # reasoning tokens before emitting the small JSON payload;
                # 400 can exhaust the budget without any visible content.
                max_tokens=1024,
            ))
        except Exception:
            logger.warning(
                "Empty-state summary generation failed for conversation %s (attempt %s)",
                label, attempt + 1, exc_info=True,
            )
            continue
        parsed = _parse_json_object(getattr(response, "content", "") or "")
        validated = validate_summary_payload(parsed) if parsed is not None else None
        if validated is not None:
            return validated
        logger.info(
            "Empty-state summary payload rejected for conversation %s (attempt %s)",
            label, attempt + 1,
        )
    return None


def summarize_conversation(
    conversation: PwanimateConversation,
    gateway: Optional[AIGateway] = None,
) -> bool:
    """
    Generate and store the empty-state summary for one conversation.

    Returns True when a usable summary was produced (including an explicit
    resumable=False verdict). On repeated invalid output the conversation is
    marked non-resumable so it is never offered on the home screen.
    """
    messages = list(
        conversation.messages.order_by("-created_at").only("role", "content", "created_at")[
            :MESSAGE_WINDOW
        ]
    )[::-1]
    user_messages = sum(1 for m in messages if m.role == "user")

    def _store(topic: str, gist: str, suggestions: list, resumable: bool) -> None:
        conversation.topic = topic
        conversation.gist = gist
        conversation.suggestions = suggestions
        conversation.resumable = resumable
        conversation.summarized_at = timezone.now()
        conversation.summary_version = SUMMARY_VERSION
        conversation.save(update_fields=[
            "topic", "gist", "suggestions", "resumable",
            "summarized_at", "summary_version", "updated_at",
        ])

    if user_messages < MIN_USER_MESSAGES or not messages:
        _store("", "", [], False)
        return True

    validated = _generate_summary(messages, gateway, conversation.pk)
    if validated is not None:
        _store(
            validated["topic"],
            validated["gist"],
            validated["suggestions"],
            validated["resumable"],
        )
        return True

    # Two strikes: never store invalid copy; mark non-resumable instead.
    _store("", "", [], False)
    return False


def summarize_engine_messages(
    messages: List[Any],
    gateway: Optional[AIGateway] = None,
    label: Any = "engine conversation",
) -> Optional[Dict[str, Any]]:
    """
    Summarize engine-store messages (``.role`` / ``.content``, oldest first).

    The engine transcript is not stored in Django, so callers cache the
    returned payload themselves. Returns a definitive non-resumable summary
    when there are fewer than MIN_USER_MESSAGES turns, or ``None`` when model
    generation/validation failed transiently and should be retried later.
    """
    window = list(messages)[-MESSAGE_WINDOW:]
    user_messages = sum(1 for m in window if getattr(m, "role", "") == "user")
    if user_messages < MIN_USER_MESSAGES or not window:
        return {"topic": "", "gist": "", "suggestions": [], "resumable": False}
    return _generate_summary(window, gateway, label)
