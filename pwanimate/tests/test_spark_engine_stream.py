"""ASGI-level regression tests for SparkEngineProxyView._proxy_stream.

Django's StreamingHttpResponse.__aiter__ fully drains synchronous
iterators (sync_to_async(list)) before sending any body bytes, which
turned the Spark events tail into a single burst at run completion.
These tests drive the response through its async iterator — the same
path the ASGI handler uses — and prove chunks arrive progressively
while the upstream stream is still open.
"""

import asyncio
import gc
import threading
from types import SimpleNamespace
from unittest import mock

from asgiref.sync import async_to_sync
from django.test import SimpleTestCase

from pwanimate.api.spark_engine import SparkEngineProxyView


class _FakeRaw:
    def __init__(self, gate):
        self.gate = gate

    def stream(self, amt, decode_content=True):
        yield b'event: stream.connected\n\n'
        self.gate.wait(10)  # simulate a blocking socket read mid-stream
        yield b'event: run.completed\n\n'


class _FakeUpstream:
    status_code = 200
    headers = {'Content-Type': 'text/event-stream'}

    def __init__(self, gate):
        self.gate = gate
        self.raw = _FakeRaw(gate)
        self.closed = False

    def close(self):
        self.closed = True
        self.gate.set()  # a real close unblocks the pending socket read

    @property
    def content(self):
        return b''


class _FakeSession:
    def __init__(self, upstream):
        self.upstream = upstream
        self.closed = False

    def request(self, **kwargs):
        return self.upstream

    def close(self):
        self.closed = True


def _request():
    return SimpleNamespace(method='GET', body=b'', GET={}, headers={})


def _make_response(upstream):
    view = SparkEngineProxyView()
    session = _FakeSession(upstream)
    with mock.patch.object(view, '_forward_headers', return_value={}), \
            mock.patch('pwanimate.api.spark_engine.requests.Session',
                       return_value=session):
        response = view._proxy_stream(
            _request(), 'http://engine/v0/runs/run_test/events')
    return response, session


class SparkEngineStreamTest(SimpleTestCase):
    def test_chunks_arrive_before_upstream_completes(self):
        async def run():
            gate = threading.Event()
            upstream = _FakeUpstream(gate)
            response, session = _make_response(upstream)

            self.assertEqual(response['Content-Type'], 'text/event-stream')
            self.assertEqual(response['X-Accel-Buffering'], 'no')

            stream = aiter(response)
            first = await asyncio.wait_for(stream.__anext__(), timeout=2)
            self.assertEqual(first, b'event: stream.connected\n\n')

            # The upstream generator is still parked on the gate: if the
            # response were buffered, no chunk could have arrived yet.
            await asyncio.sleep(0.2)
            self.assertFalse(upstream.closed)
            pending = asyncio.ensure_future(stream.__anext__())
            done, _ = await asyncio.wait({pending}, timeout=0.3)
            self.assertEqual(done, set())

            gate.set()
            second = await asyncio.wait_for(pending, timeout=2)
            self.assertEqual(second, b'event: run.completed\n\n')
            with self.assertRaises(StopAsyncIteration):
                await stream.__anext__()
            self.assertTrue(upstream.closed)
            self.assertTrue(session.closed)

        async_to_sync(run)()

    def test_client_disconnect_closes_upstream_and_session(self):
        async def run():
            gate = threading.Event()
            upstream = _FakeUpstream(gate)
            response, session = _make_response(upstream)

            stream = aiter(response)
            first = await asyncio.wait_for(stream.__anext__(), timeout=2)
            self.assertEqual(first, b'event: stream.connected\n\n')

            # Simulate the client going away mid-stream, then the request
            # finishing — the response object is dropped, which releases the
            # inner async generators for finalization.
            await stream.aclose()
            del response
            gc.collect()

            # Closing the async generator must close the upstream response,
            # which unblocks the pump thread and releases the session.
            for _ in range(100):
                if upstream.closed and session.closed:
                    break
                await asyncio.sleep(0.05)
            self.assertTrue(upstream.closed)
            self.assertTrue(session.closed)

        async_to_sync(run)()
