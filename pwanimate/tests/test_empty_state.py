"""
Tests for the personalized Spark empty state.

Covers build_empty_state selection logic (time-of-day buckets, weekend and
idle extras, recency window, duplicate-topic merge, no-repeat rule, invalid
field fallback, locale-safe names) and the conversation-summary output
validator used before any generated copy is stored.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from django.test import SimpleTestCase

from pwanimate.services import empty_state
from pwanimate.services.conversation_summary import validate_summary_payload

UTC = timezone.utc


def _user(name="Amina", pk=7):
    return SimpleNamespace(
        pk=pk,
        username="amina",
        first_name=name,
        last_name="",
        pwanimate_preferences=None,
    )


def _chat(topic="Linear Algebra", gist="reviewing eigenvalue problems",
          suggestions=None, resumable=True, chat_id="c1",
          last_message_at=None, updated_at=None):
    return SimpleNamespace(
        id=chat_id,
        topic=topic,
        gist=gist,
        suggestions=suggestions if suggestions is not None else ["Quiz me on eigenvalues"],
        resumable=resumable,
        last_message_at=last_message_at,
        updated_at=updated_at,
    )


def _build(chats, now, **kwargs):
    kwargs.setdefault("seed", "test-seed")
    return empty_state.build_empty_state(
        user=_user(),
        chats=chats,
        now=now,
        timezone_name="UTC",
        **kwargs,
    )


class BuildEmptyStateBucketsTests(SimpleTestCase):
    """Each local time-of-day bucket picks from its own greeting/headline pool."""

    BASE = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)  # Monday

    def _chat_at(self, hours_ago=2):
        return _chat(last_message_at=self.BASE - timedelta(hours=hours_ago))

    def test_morning_bucket(self):
        now = self.BASE.replace(hour=8)
        payload = _build([self._chat_at()], now)
        self.assertEqual(payload["mode"], "personalized")
        self.assertTrue(payload["greeting"].startswith(("Good morning", "Morning", "Early start", "Hey")))
        self.assertIn("Linear Algebra", payload["headline"])

    def test_afternoon_bucket(self):
        now = self.BASE.replace(hour=14)
        payload = _build([self._chat_at()], now)
        self.assertIn("afternoon", payload["greeting"].lower())

    def test_evening_bucket(self):
        now = self.BASE.replace(hour=18)
        payload = _build([self._chat_at()], now)
        self.assertIn("evening", payload["greeting"].lower())

    def test_night_bucket(self):
        now = self.BASE.replace(hour=23)
        payload = _build([self._chat_at()], now)
        self.assertTrue(
            payload["greeting"].startswith(("Still up", "Late one", "Night owl", "Burning"))
        )

    def test_invalid_timezone_falls_back_to_utc(self):
        now = self.BASE.replace(hour=8)
        payload = empty_state.build_empty_state(
            user=_user(), chats=[self._chat_at()], now=now,
            timezone_name="Not/AZone", seed="s",
        )
        self.assertEqual(payload["mode"], "personalized")


class BuildEmptyStateSelectionTests(SimpleTestCase):
    NOW = datetime(2026, 1, 5, 10, 0, tzinfo=UTC)  # Monday morning

    def _recent_chat(self, **kwargs):
        kwargs.setdefault("last_message_at", self.NOW - timedelta(hours=2))
        return _chat(**kwargs)

    def test_no_resumable_chats_returns_starters(self):
        payload = _build([self._recent_chat(resumable=False)], self.NOW)
        self.assertEqual(payload["mode"], "starters")
        self.assertEqual(payload["headline"], "What are we working on?")
        self.assertEqual(payload["subline"], "Ask anything, or start with one of these.")
        self.assertIsNone(payload["continue_chat_id"])
        self.assertEqual(len(payload["suggestions"]), 3)

    def test_no_chats_returns_starters(self):
        payload = _build([], self.NOW)
        self.assertEqual(payload["mode"], "starters")

    def test_greeting_only_chat_ignored(self):
        payload = _build([self._recent_chat(topic="", gist="", resumable=False)], self.NOW)
        self.assertEqual(payload["mode"], "starters")

    def test_chats_older_than_14_days_excluded(self):
        old = self._recent_chat(last_message_at=self.NOW - timedelta(days=15))
        payload = _build([old], self.NOW)
        self.assertEqual(payload["mode"], "starters")

    def test_duplicate_topics_merge_to_most_recent(self):
        older = self._recent_chat(
            topic="linear algebra", chat_id="old",
            last_message_at=self.NOW - timedelta(days=3),
            suggestions=["Old suggestion"],
        )
        newer = self._recent_chat(
            topic="Linear Algebra", chat_id="new",
            last_message_at=self.NOW - timedelta(hours=1),
            suggestions=["New suggestion"],
        )
        payload = _build([older, newer], self.NOW)
        self.assertEqual(payload["continue_chat_id"], "new")
        self.assertEqual(payload["suggestions"][0]["text"], "New suggestion")

    def test_suggestions_drawn_from_distinct_topics(self):
        c1 = self._recent_chat(topic="Linear Algebra", chat_id="a",
                               suggestions=["Quiz me on eigenvalues", "Extra one"])
        c2 = self._recent_chat(topic="Organic Chemistry", chat_id="b",
                               last_message_at=self.NOW - timedelta(hours=5),
                               suggestions=["Explain SN1 vs SN2"])
        c3 = self._recent_chat(topic="World History", chat_id="c",
                               last_message_at=self.NOW - timedelta(hours=9),
                               suggestions=["Timeline the Cold War"])
        payload = _build([c1, c2, c3], self.NOW)
        self.assertEqual(len(payload["suggestions"]), 3)
        self.assertEqual(payload["suggestions"][0]["conversation_id"], "a")
        conv_ids = {s["conversation_id"] for s in payload["suggestions"]}
        self.assertEqual(conv_ids, {"a", "b", "c"})

    def test_no_repeat_rule_prefers_fresh_line_ids(self):
        bank = empty_state.load_wording_bank()
        bucket = "morning"
        all_greeting_ids = {line["id"] for line in bank["greetings"][bucket]}
        # Leave exactly one greeting unseen; it must be the one rendered.
        remaining = sorted(all_greeting_ids)[0]
        excluded = all_greeting_ids - {remaining}
        payload = _build([self._recent_chat()], self.NOW, last_shown_ids=excluded)
        expected = next(
            line["text"].replace("{n}", "Amina")
            for line in bank["greetings"][bucket] if line["id"] == remaining
        )
        self.assertEqual(payload["greeting"], expected)
        self.assertNotIn(remaining, excluded)

    def test_deterministic_seed_same_output(self):
        chats = [self._recent_chat()]
        p1 = _build(chats, self.NOW, seed="abc")
        p2 = _build(chats, self.NOW, seed="abc")
        self.assertEqual(p1, p2)

    def test_invalid_summary_fields_fall_back_to_starters(self):
        bad_gist = self._recent_chat(gist="was reviewing matrices!")
        payload = _build([bad_gist], self.NOW)
        self.assertEqual(payload["mode"], "starters")

    def test_missing_suggestions_fall_back_to_starters(self):
        chat = self._recent_chat(suggestions=[])
        payload = _build([chat], self.NOW)
        self.assertEqual(payload["mode"], "starters")

    def test_locale_safe_name_strips_braces(self):
        user = _user(name="A{mi}na")
        payload = empty_state.build_empty_state(
            user=user, chats=[self._recent_chat()], now=self.NOW,
            timezone_name="UTC", seed="s",
        )
        self.assertNotIn("{", payload["greeting"])
        self.assertNotIn("}", payload["greeting"])


class WeekendAndIdleExtrasTests(SimpleTestCase):
    def test_weekend_extra_appears_in_headline_pool(self):
        # Saturday 2026-01-03, 10:00 UTC.
        saturday = datetime(2026, 1, 3, 10, 0, tzinfo=UTC)
        chat = _chat(last_message_at=saturday - timedelta(hours=2))
        saw_weekend_line = False
        for seed in range(40):
            payload = empty_state.build_empty_state(
                user=_user(), chats=[chat], now=saturday,
                timezone_name="UTC", seed=f"wk-{seed}",
            )
            if "session on Linear Algebra" in payload["headline"]:
                saw_weekend_line = True
                break
        self.assertTrue(saw_weekend_line, "weekend extra headline never selected")

    def test_idle_24h_extra_appears_in_headline_pool(self):
        monday = datetime(2026, 1, 5, 10, 0, tzinfo=UTC)
        chat = _chat(last_message_at=monday - timedelta(hours=30))
        saw_idle_line = False
        for seed in range(40):
            payload = empty_state.build_empty_state(
                user=_user(), chats=[chat], now=monday,
                timezone_name="UTC", seed=f"idle-{seed}",
            )
            if "couple of days" in payload["headline"]:
                saw_idle_line = True
                break
        self.assertTrue(saw_idle_line, "idle-24h extra headline never selected")

    def test_when_phrase_buckets(self):
        bank = empty_state.load_wording_bank()
        self.assertEqual(empty_state.when_phrase(1, bank), "a moment ago")
        self.assertEqual(empty_state.when_phrase(8, bank), "earlier today")
        self.assertEqual(empty_state.when_phrase(15, bank), "this morning")
        self.assertEqual(empty_state.when_phrase(25, bank), "yesterday")
        self.assertEqual(empty_state.when_phrase(100, bank), "a couple of days ago")


class SummaryValidationTests(SimpleTestCase):
    def test_valid_payload_accepted(self):
        result = validate_summary_payload({
            "topic": "Linear Algebra",
            "gist": "reviewing eigenvalue problems",
            "suggestions": ["Quiz me on eigenvalues", "Explain the trace rule"],
            "resumable": True,
        })
        self.assertEqual(result["topic"], "Linear Algebra")
        self.assertEqual(len(result["suggestions"]), 2)
        self.assertTrue(result["resumable"])

    def test_rejects_quotes_and_exclamations(self):
        self.assertIsNone(validate_summary_payload({
            "topic": "Say \"hi\" now",
            "gist": "reviewing eigenvalues",
            "suggestions": ["Quiz me", "Explain more"],
            "resumable": True,
        }))
        self.assertIsNone(validate_summary_payload({
            "topic": "Linear Algebra",
            "gist": "reviewing eigenvalues!",
            "suggestions": ["Quiz me", "Explain more"],
            "resumable": True,
        }))

    def test_rejects_over_length_topic(self):
        self.assertIsNone(validate_summary_payload({
            "topic": "one two three four five",
            "gist": "reviewing eigenvalues",
            "suggestions": ["Quiz me", "Explain more"],
            "resumable": True,
        }))

    def test_rejects_over_length_suggestion(self):
        self.assertIsNone(validate_summary_payload({
            "topic": "Linear Algebra",
            "gist": "reviewing eigenvalues",
            "suggestions": ["x" * 61, "Explain more"],
            "resumable": True,
        }))

    def test_rejects_wrong_shape(self):
        self.assertIsNone(validate_summary_payload(["not", "a", "dict"]))
        self.assertIsNone(validate_summary_payload({
            "topic": "Linear Algebra",
            "gist": "reviewing eigenvalues",
            "suggestions": ["only one"],
            "resumable": True,
        }))
        self.assertIsNone(validate_summary_payload({
            "topic": "Linear Algebra",
            "gist": "reviewing eigenvalues",
            "suggestions": ["Quiz me", "Explain more"],
            "resumable": "yes",
        }))
        self.assertIsNone(validate_summary_payload({
            "topic": "Linear Algebra",
            "gist": "reviewing eigenvalues",
            "suggestions": ["Quiz me", "Explain more"],
            "resumable": True,
            "extra": "field",
        }))

    def test_non_resumable_normalizes_to_empty_fields(self):
        result = validate_summary_payload({
            "topic": "ignored",
            "gist": "ignored",
            "suggestions": ["a", "b"],
            "resumable": False,
        })
        self.assertEqual(result, {
            "topic": "", "gist": "", "suggestions": [], "resumable": False,
        })

    def test_gist_must_start_with_ing_verb_or_preposition(self):
        self.assertIsNone(validate_summary_payload({
            "topic": "Linear Algebra",
            "gist": "the eigenvalue chapter",
            "suggestions": ["Quiz me", "Explain more"],
            "resumable": True,
        }))
        ok = validate_summary_payload({
            "topic": "Linear Algebra",
            "gist": "in the middle of eigenvalue practice",
            "suggestions": ["Quiz me", "Explain more"],
            "resumable": True,
        })
        self.assertIsNotNone(ok)
