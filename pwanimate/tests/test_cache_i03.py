"""RAG-I03 cache infrastructure tests — isolation, freshness, invalidation,
coalescing, stale-fill prevention. Uses in-memory stores; no DB, no network.
"""

import threading
import time
import unittest
from types import SimpleNamespace

from pwanimate.cache import (
    CacheKeyError,
    InvalidationSignal,
    LocMemStore,
    RagCacheService,
    build_key,
    cached_capability_read,
    cached_query_embedding,
    metrics,
    source_version,
)


def _service(now=None, **kwargs):
    store = LocMemStore(now=now)
    return RagCacheService(store=store, l1_store_instance=LocMemStore(now=now), now=now, **kwargs), store


def _user(pk=7, authenticated=True):
    return SimpleNamespace(pk=pk, is_authenticated=authenticated, is_anonymous=not authenticated)


def _principal_scope(pid="principal:user:7"):
    return {"kind": "principal", "application_id": "app:vasto", "principal_id": pid}


def _session_scope(sid="sess:s1", pid="principal:user:7"):
    return {"kind": "session", "session_id": sid, "principal_id": pid}


def _run_scope(rid="run:r1"):
    return {"kind": "run", "run_id": rid}


def _catalogue_scope():
    return {"kind": "catalogue", "provider_id": "provider:vasto"}


class KeyTests(unittest.TestCase):
    def test_deterministic_and_isolated(self):
        a = build_key("L3", _principal_scope("principal:user:1"), "app.timetable", {"w": 3})
        b = build_key("L3", _principal_scope("principal:user:1"), "app.timetable", {"w": 3})
        c = build_key("L3", _principal_scope("principal:user:2"), "app.timetable", {"w": 3})
        self.assertEqual(a.serialize(), b.serialize())
        self.assertNotEqual(a.serialize(), c.serialize())

    def test_layer_scope_binding(self):
        with self.assertRaises(CacheKeyError):
            build_key("L1", _session_scope(), "app.timetable")
        with self.assertRaises(CacheKeyError):
            build_key("L4", _principal_scope(), "catalogue.docs")
        # catalogue scope rejects principal-identifying fields
        with self.assertRaises(CacheKeyError):
            build_key("L4", {"kind": "catalogue", "provider_id": "provider:vasto",
                             "principal_id": "principal:user:1"}, "catalogue.docs")

    def test_source_version_tuple(self):
        sv = source_version(data_revision=7, document_version=3, index_version="idx_9",
                            embedding_model_revision="e5@r1")
        self.assertIn("rev:7", sv)
        self.assertIn("docv:3", sv)
        self.assertIn("idxv:idx_9", sv)
        self.assertIn("model:e5@r1", sv)


class FreshnessTests(unittest.TestCase):
    def test_hit_miss_ttl(self):
        now = [1000.0]
        svc, _ = _service(now=lambda: now[0])
        key = build_key("L3", _principal_scope(), "app.units")
        self.assertEqual(svc.get(key).status, "miss")
        svc.set(key, {"units": ["MATH101"]}, freshness={"ttl_seconds": 60})
        self.assertEqual(svc.get(key).status, "hit")
        now[0] += 61
        self.assertEqual(svc.get(key).status, "miss")

    def test_reauthorization_fails_closed(self):
        svc, _ = _service()
        key = build_key("L2", _session_scope(), "documents.retrieve")
        svc.set(key, {"ev": "secret"}, freshness={"requires_reauthorization": True, "ttl_seconds": 600})
        # No reauthorizer → closed
        r = svc.get(key)
        self.assertEqual(r.status, "stale_rejected")
        self.assertIsNone(r.payload)
        # Denied → closed, payload withheld
        r = svc.get(key, reauthorize=lambda e: False)
        self.assertEqual(r.status, "stale_rejected")
        self.assertIsNone(r.payload)
        # Authorized → hit
        r = svc.get(key, reauthorize=lambda e: True)
        self.assertEqual(r.status, "hit")
        self.assertEqual(r.payload, {"ev": "secret"})

    def test_l4_rejects_private_capability(self):
        svc, _ = _service()
        key = build_key("L4", _catalogue_scope(), "app.timetable")
        with self.assertRaises(CacheKeyError):
            svc.set(key, {"t": 1})
        ok = build_key("L4", _catalogue_scope(), "catalogue.documents")
        svc.set(ok, {"docs": []})
        self.assertEqual(svc.get(ok).status, "hit")


class InvalidationTests(unittest.TestCase):
    def test_document_signal_orphans_via_epoch_and_tag(self):
        svc, _ = _service()
        k1 = build_key("L2", _session_scope(), "documents.retrieve", {"q": "x"})
        svc.set(k1, {"ev": 1}, tags=["doc:doc_42"])
        k2 = build_key("L2", _session_scope("sess:s2"), "documents.retrieve", {"q": "y"})
        svc.set(k2, {"ev": 2})
        svc.invalidate(InvalidationSignal(kind="document_deleted", document_id="doc:doc_42"))
        # Tagged entry eagerly deleted; epoch bump also orphans anything missed.
        self.assertEqual(svc.get(k1).status, "miss")
        self.assertEqual(svc.get(k2).status, "hit")

    def test_principal_signals_isolate(self):
        svc, _ = _service()
        ka = build_key("L3", _principal_scope("principal:user:a"), "app.timetable")
        kb = build_key("L3", _principal_scope("principal:user:b"), "app.timetable")
        svc.set(ka, {"who": "a"})
        svc.set(kb, {"who": "b"})
        svc.invalidate(InvalidationSignal(kind="consent_revoked", principal_id="principal:user:a"))
        self.assertEqual(svc.get(ka).status, "miss")
        self.assertEqual(svc.get(kb).status, "hit")

    def test_account_switch(self):
        svc, _ = _service()
        k = build_key("L3", _principal_scope("principal:user:a"), "app.units")
        svc.set(k, {"u": 1})
        svc.invalidate(InvalidationSignal(kind="account_switch", principal_id="principal:user:a"))
        self.assertEqual(svc.get(k).status, "miss")

    def test_embedding_model_change(self):
        svc, _ = _service()
        key = build_key("L3", _principal_scope(), "embed.query", {"q": "x"})
        svc.set(key, [0.1], epochs=svc._capture_epochs(key, extra=(("global", "embedding_model"),)))
        svc.invalidate(InvalidationSignal(kind="embedding_model_changed"))
        self.assertEqual(svc.get(key).status, "miss")

    def test_manual_purge(self):
        svc, _ = _service()
        k = build_key("L4", _catalogue_scope(), "catalogue.documents")
        svc.set(k, {"d": 1})
        svc.invalidate(InvalidationSignal(kind="manual_purge"))
        self.assertEqual(svc.get(k).status, "miss")


class StaleFillTests(unittest.TestCase):
    def test_invalidation_during_load_discards_result(self):
        svc, _ = _service()
        scope = _principal_scope()
        calls = []

        def loader():
            calls.append(1)
            # Simulate invalidation landing while upstream work is in flight.
            svc.invalidate(InvalidationSignal(kind="consent_revoked", principal_id=scope["principal_id"]))
            return {"fresh_but_stale": True}

        payload = svc.cached_read(
            layer="L3", scope=scope, capability="app.timetable",
            loader=loader, coalesce=False,
        )
        self.assertEqual(payload, {"fresh_but_stale": True})  # returned to caller…
        # …but NOT stored: next read misses and reloads.
        self.assertEqual(len(calls), 1)
        svc.cached_read(layer="L3", scope=scope, capability="app.timetable",
                        loader=lambda: {"v": 2}, coalesce=False)
        # Second call went through loader again because first write was dropped.
        self.assertEqual(svc.get(build_key("L3", scope, "app.timetable")).status, "hit")

    def test_coalescing_single_flight(self):
        svc, _ = _service()
        calls = []
        barrier = threading.Barrier(4)

        def loader():
            calls.append(1)
            time.sleep(0.05)
            return {"v": len(calls)}

        results = []

        def worker():
            barrier.wait()
            results.append(svc.cached_read(
                layer="L3", scope=_principal_scope(), capability="app.units",
                loader=loader, coalesce=True,
            ))

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(calls), 1)
        self.assertTrue(all(r == results[0] for r in results))


class CapabilityTests(unittest.TestCase):
    def test_unauthenticated_bypasses_cache(self):
        calls = []
        anon = _user(authenticated=False)
        out = cached_capability_read("timetable", anon, lambda: calls.append(1) or {"t": 1})
        self.assertEqual(out, {"t": 1})
        out2 = cached_capability_read("timetable", anon, lambda: calls.append(1) or {"t": 2})
        self.assertEqual(out2, {"t": 2})
        self.assertEqual(len(calls), 2)

    def test_authenticated_uses_cache(self):
        svc, _ = _service()
        user = _user(11)
        calls = []

        def loader():
            calls.append(1)
            return {"units": ["A"]}

        r1 = cached_capability_read("enrolled_units", user, loader, service=svc)
        r2 = cached_capability_read("enrolled_units", user, loader, service=svc)
        self.assertEqual(r1, r2)
        self.assertEqual(len(calls), 1)

    def test_query_embedding_isolation(self):
        svc, _ = _service()
        user_a, user_b = _user(1), _user(2)
        embed_calls = []

        def embed(q):
            embed_calls.append(q)
            return [0.1, 0.2]

        va = cached_query_embedding(user_a, "what is entropy", embed, service=svc)
        vb = cached_query_embedding(user_b, "what is entropy", embed, service=svc)
        va2 = cached_query_embedding(user_a, "what is entropy", embed, service=svc)
        self.assertEqual(va, vb)
        self.assertEqual(va, va2)
        self.assertEqual(len(embed_calls), 2)  # once per principal

    def test_query_embedding_invalidated_on_model_change(self):
        svc, _ = _service()
        user = _user(3)
        calls = []

        def embed(q):
            calls.append(1)
            return [0.5]

        cached_query_embedding(user, "q", embed, embedding_model_revision="e5@r1", service=svc)
        cached_query_embedding(user, "q", embed, embedding_model_revision="e5@r1", service=svc)
        self.assertEqual(len(calls), 1)
        svc.invalidate(InvalidationSignal(kind="embedding_model_changed"))
        cached_query_embedding(user, "q", embed, embedding_model_revision="e5@r2", service=svc)
        self.assertEqual(len(calls), 2)


class MetricsTests(unittest.TestCase):
    def test_metrics_recorded_without_content(self):
        metrics.reset()
        svc, _ = _service()
        key = build_key("L3", _principal_scope(), "app.timetable")
        svc.set(key, {"secret": "payload"})
        svc.get(key)
        snap = metrics.snapshot()
        blob = str(snap)
        self.assertIn("cache_hit", blob)
        self.assertNotIn("secret", blob)
        self.assertNotIn("payload", blob)


if __name__ == "__main__":
    unittest.main()
