"""
    .. module:: ccai.tests.singlehost.integrationruntime.results.streaming.test_resultstreamer_delivery
    :platform: Darwin, Linux, Unix, Windows
    :synopsis: Regression tests for the delivery guarantees of the ResultStreamer: draining the
               queue on stop() and reconnecting after a failed send.

    .. moduleauthor:: CodeCraftX
"""

import time

from ccai.testbase.results.model.streaminginfo import StreamingInfo, StreamingProtocol

from ccai.integrationruntime.results.streaming.resultstreamer import ResultStreamer


class _FakeStreamer(ResultStreamer):
    """
        A streamer that records the results it sends; each send takes ``send_delay``
        seconds and the first ``failures`` sends raise a ConnectionError.
    """

    def __init__(self, streaming_info, send_delay: float = 0.0, failures: int = 0):
        super().__init__(streaming_info)
        self.delivered = []
        self.connect_calls = 0
        self._send_delay = send_delay
        self._failures_left = failures
        return

    def _connect(self):
        self.connect_calls += 1
        self._connected = True
        return

    def _disconnect(self):
        self._connected = False
        return

    def _send_result(self, result_dict, is_preview):
        time.sleep(self._send_delay)
        if self._failures_left > 0:
            self._failures_left -= 1
            raise ConnectionError("endpoint went away")
        self.delivered.append(result_dict["n"])
        return


def _make_rest_info(batch_size: int = 1, reconnect_on_failure: bool = True) -> StreamingInfo:
    rtnval = StreamingInfo(protocol=StreamingProtocol.REST, streaming_url="http://127.0.0.1:9/unused",
                           batch_size=batch_size, batch_timeout=0.05, reconnect_on_failure=reconnect_on_failure,
                           reconnect_interval=0.0)
    return rtnval


# ---------------------------------------------------------------------------
# MYT-338: stop(drain_timeout=...) delivers the results still queued
# ---------------------------------------------------------------------------


def test_stop_with_drain_timeout_delivers_results_still_queued() -> None:
    """stop(drain_timeout=...) sends every result queued before stop()."""
    streamer = _FakeStreamer(_make_rest_info(), send_delay=0.05)
    streamer.start()
    for n in range(10):
        streamer.stream_result({"n": n})

    streamer.stop(drain_timeout=10.0)

    assert streamer.delivered == list(range(10)), streamer.delivered
    assert streamer.is_running is False
    return


def test_stop_with_drain_timeout_flushes_a_partial_batch() -> None:
    """stop(drain_timeout=...) flushes a batch that has not reached its batch size."""
    info = StreamingInfo(protocol=StreamingProtocol.REST, streaming_url="http://127.0.0.1:9/unused",
                         batch_size=100, batch_timeout=60.0)
    streamer = _FakeStreamer(info)
    streamer.start()
    for n in range(3):
        streamer.stream_result({"n": n})

    streamer.stop(drain_timeout=10.0)

    assert streamer.delivered == [0, 1, 2], streamer.delivered
    return


def test_stop_without_drain_timeout_keeps_discarding() -> None:
    """stop() without a drain_timeout keeps the documented behaviour of discarding the queue (D10)."""
    streamer = _FakeStreamer(_make_rest_info(), send_delay=0.05)
    streamer.start()
    for n in range(10):
        streamer.stream_result({"n": n})

    streamer.stop()

    assert len(streamer.delivered) < 10, streamer.delivered
    return


# ---------------------------------------------------------------------------
# MYT-339: a failed send reconnects and retries the result
# ---------------------------------------------------------------------------


def test_send_failure_triggers_reconnect_and_retry() -> None:
    """With reconnect_on_failure, a failed send reconnects and the result is delivered on the retry."""
    streamer = _FakeStreamer(_make_rest_info(reconnect_on_failure=True), failures=1)
    streamer.start()
    try:
        streamer.stream_result({"n": 1})
        deadline = time.time() + 5.0
        while time.time() < deadline and streamer.delivered != [1]:
            time.sleep(0.02)
        stats = streamer.stats
    finally:
        streamer.stop()

    assert streamer.delivered == [1]
    assert stats["reconnects"] == 1, stats
    assert stats["errors"] == 1, stats
    assert streamer.connect_calls >= 2
    return


def test_send_failure_without_reconnect_is_not_retried() -> None:
    """Without reconnect_on_failure, a failed send is counted and the result is not retried."""
    streamer = _FakeStreamer(_make_rest_info(reconnect_on_failure=False), failures=1)
    streamer.start()
    try:
        streamer.stream_result({"n": 1})
        deadline = time.time() + 5.0
        while time.time() < deadline and streamer.stats["errors"] == 0:
            time.sleep(0.02)
        time.sleep(0.2)
        stats = streamer.stats
    finally:
        streamer.stop()

    assert streamer.delivered == []
    assert stats["reconnects"] == 0, stats
    assert stats["errors"] == 1, stats
    return


def test_send_failure_retry_is_bounded() -> None:
    """A result whose sends keep failing is retried once and then counted as lost."""
    streamer = _FakeStreamer(_make_rest_info(reconnect_on_failure=True), failures=5)
    streamer.start()
    try:
        streamer.stream_result({"n": 1})
        deadline = time.time() + 5.0
        while time.time() < deadline and streamer.stats["errors"] < 2:
            time.sleep(0.02)
        time.sleep(0.2)
        stats = streamer.stats
    finally:
        streamer.stop()

    assert streamer.delivered == []
    assert stats["reconnects"] == 1, stats
    assert stats["errors"] == 2, stats
    return
