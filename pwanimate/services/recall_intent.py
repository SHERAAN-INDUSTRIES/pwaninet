"""Shared, whole-request recall cues; never authorization to resume or write."""
import re

_RECENT_LEARNING = re.compile(
    r"(?:spark[,! ]+)?(?:what (?:were we|was i|did we|did i) "
    r"(?:study(?:ing)?|learn(?:ing)?|cover(?:ing)?|discuss(?:ing)?|devour(?:ing)?|work(?:ing)? on|do(?:ing)?)"
    r"(?: (?:last time|last session|previously|in (?:our|my|the) (?:last|previous) (?:chat|conversation|lesson|session)))?"
    r"|where did we (?:stop|leave off)|what was (?:our|my) last (?:topic|lesson|session))"
    r"[.!? ]*", re.I)

# Deliberate, user-initiated recall. These are not authorization to resume or
# write, and they still pass through owner/status/consent filtering.
_EXPLICIT_RECALL = re.compile(
    r"\b(?:what (?:do you|have you) remember(?: about me)?|"
    r"what have i (?:told|shared with) you(?: about me)?|"
    r"do you remember(?: me| anything about me| what i)|"
    r"recall (?:my|what i|about me)|"
    r"what do you know about me|"
    r"my (?:saved )?memor(?:y|ies))\b", re.I)

_PREFERENCE_QUERY = re.compile(
    r"\b(?:what (?:are|do) my (?:response )?preferences?|"
    r"what (?:are|do) i prefer|"
    r"how (?:do|should) (?:i|you) (?:like|prefer|respond|format)|"
    r"my (?:response )?preferences?|"
    r"preferred response (?:length|format|language)|"
    r"do you (?:know|remember) my preferences?)\b", re.I)


def is_recent_learning_recall(query):
    return bool(_RECENT_LEARNING.fullmatch(str(query or '').strip()))


def is_explicit_memory_recall(query):
    return bool(_EXPLICIT_RECALL.search(str(query or '')))


def is_preference_query(query):
    return bool(_PREFERENCE_QUERY.search(str(query or '')))
