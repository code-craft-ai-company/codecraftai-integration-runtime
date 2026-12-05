"""
    .. module:: ccai.tests.singlehost.integrationruntime.results.streaming.test_resultstreamer_aspects
    :platform: Darwin, Linux, Unix, Windows
    :synopsis: D31 follow-up to MYT-339: whether a failed send reconnects and is retried, how many
               times and for which exceptions comes from the streamer's AspectsStreaming; the defaults
               and the deprecated StreamingInfo.reconnect_on_failure flag keep the released behaviour.

    .. moduleauthor:: CodeCraftX
"""

from ccai.errors.exceptions import ConfigurationError, SemanticError

from ccai.testbase.results.model.streaminginfo import StreamingInfo, StreamingProtocol

from ccai.integrationruntime.results.streaming import AspectsStreaming, DEFAULT_STREAMING_ASPECTS
from ccai.integrationruntime.results.streaming.resultstreamer import (
    SEND_RETRY_LIMIT,
    ResultStreamer,
    create_result_streamer
)


class _ScriptedStreamer(ResultStreamer):
    """
        A streamer whose sends raise the queued ``failures`` in order and then succeed.
    """

    def __init__(self, streaming_info, failures=(), *, aspects=DEFAULT_STREAMING_ASPECTS):
        super().__init__(streaming_info, aspects=aspects)
        self.delivered = []
        self.send_calls = 0
        self._failures = list(failures)
        return

    def _connect(self):
        self._connected = True
        return

    def _disconnect(self):
        self._connected = False
        return

    def _send_result(self, result_dict, is_preview):
        self.send_calls += 1
        if self._failures:
            raise self._failures.pop(0)
        self.delivered.append(result_dict["n"])
        return


def _make_info(reconnect_on_failure: bool = True) -> StreamingInfo:
    rtnval = StreamingInfo(protocol=StreamingProtocol.REST, streaming_url="http://127.0.0.1:9/unused",
                           reconnect_on_failure=reconnect_on_failure, reconnect_interval=0.0)
    return rtnval


def _send(streamer: _ScriptedStreamer):
    """
        Sends one result through the reconnecting send path; returns the exception it raised, if any.
    """
    rtnval = None
    try:
        streamer._send_result_with_reconnect({"n": 1}, False)
    except Exception as err:
        rtnval = err
    return rtnval


def test_default_aspects_match_the_released_behaviour() -> None:
    """The default aspects defer to the StreamingInfo flag, send twice at most and retry any Exception."""
    assert DEFAULT_STREAMING_ASPECTS.reconnect_on_failure is None
    assert DEFAULT_STREAMING_ASPECTS.max_attempts == 2
    assert DEFAULT_STREAMING_ASPECTS.allowed_connection_exceptions == (Exception,)
    assert SEND_RETRY_LIMIT == 1
    return


def test_default_aspects_follow_the_deprecated_flag() -> None:
    """Without aspects, StreamingInfo.reconnect_on_failure decides whether a failure reconnects."""
    assert _ScriptedStreamer(_make_info(reconnect_on_failure=True)).reconnect_on_failure is True
    assert _ScriptedStreamer(_make_info(reconnect_on_failure=False)).reconnect_on_failure is False
    return


def test_default_aspects_retry_once_after_reconnect() -> None:
    """With the defaults and the flag set, a failed send reconnects and is retried once."""
    streamer = _ScriptedStreamer(_make_info(), failures=[ValueError("bad frame")])
    raised = _send(streamer)
    assert raised is None, raised
    assert streamer.delivered == [1]
    assert streamer.stats["reconnects"] == 1, streamer.stats
    return


def test_default_aspects_give_up_after_one_retry() -> None:
    """With the defaults, the failure of the second send is raised."""
    streamer = _ScriptedStreamer(_make_info(), failures=[ConnectionError("down")] * 3)
    raised = _send(streamer)
    assert isinstance(raised, ConnectionError), raised
    assert streamer.send_calls == 2
    assert streamer.stats["reconnects"] == 1, streamer.stats
    return


def test_aspects_enable_reconnect_over_the_flag() -> None:
    """An aspects value of True reconnects even when the deprecated flag is off."""
    aspects = AspectsStreaming(reconnect_on_failure=True)
    streamer = _ScriptedStreamer(_make_info(reconnect_on_failure=False), failures=[ConnectionError("down")],
                                 aspects=aspects)
    raised = _send(streamer)
    assert raised is None, raised
    assert streamer.delivered == [1]
    return


def test_aspects_disable_reconnect_over_the_flag() -> None:
    """An aspects value of False sends once even when the deprecated flag is on."""
    aspects = AspectsStreaming(reconnect_on_failure=False)
    streamer = _ScriptedStreamer(_make_info(reconnect_on_failure=True), failures=[ConnectionError("down")],
                                 aspects=aspects)
    raised = _send(streamer)
    assert isinstance(raised, ConnectionError), raised
    assert streamer.send_calls == 1
    assert streamer.stats["reconnects"] == 0, streamer.stats
    return


def test_aspects_widen_the_attempts() -> None:
    """max_attempts=4 reconnects and re-sends up to three times."""
    aspects = AspectsStreaming(max_attempts=4)
    streamer = _ScriptedStreamer(_make_info(), failures=[ConnectionError("down")] * 3, aspects=aspects)
    raised = _send(streamer)
    assert raised is None, raised
    assert streamer.delivered == [1]
    assert streamer.stats["reconnects"] == 3, streamer.stats
    assert streamer.stats["errors"] == 3, streamer.stats
    return


def test_aspects_narrow_the_attempts() -> None:
    """max_attempts=1 sends once even with reconnecting enabled."""
    aspects = AspectsStreaming(reconnect_on_failure=True, max_attempts=1)
    streamer = _ScriptedStreamer(_make_info(), failures=[ConnectionError("down")], aspects=aspects)
    raised = _send(streamer)
    assert isinstance(raised, ConnectionError), raised
    assert streamer.send_calls == 1
    return


def test_aspects_narrow_the_exceptions() -> None:
    """An exception outside allowed_connection_exceptions propagates without a reconnect."""
    aspects = AspectsStreaming(allowed_connection_exceptions=(ConnectionError,))
    streamer = _ScriptedStreamer(_make_info(), failures=[ValueError("bad frame")], aspects=aspects)
    raised = _send(streamer)
    assert isinstance(raised, ValueError), raised
    assert streamer.send_calls == 1
    assert streamer.stats["reconnects"] == 0, streamer.stats
    return


def test_aspects_narrowed_exceptions_still_retry_listed_types() -> None:
    """A listed exception type (and its subclasses) still reconnects and is retried."""
    aspects = AspectsStreaming(allowed_connection_exceptions=(ConnectionError,))
    streamer = _ScriptedStreamer(_make_info(), failures=[ConnectionResetError("reset")], aspects=aspects)
    raised = _send(streamer)
    assert raised is None, raised
    assert streamer.delivered == [1]
    return


def test_aspects_are_validated() -> None:
    """Invalid aspects values raise SemanticError at construction."""
    bad_values = [
        {"reconnect_on_failure": "yes"},
        {"max_attempts": 0},
        {"allowed_connection_exceptions": ("ConnectionError",)},
        {"allowed_connection_exceptions": (BaseException,)},
        {"allowed_connection_exceptions": (ConfigurationError,)},
    ]
    for bad in bad_values:
        raised = None
        try:
            AspectsStreaming(**bad)
        except SemanticError as err:
            raised = err
        assert raised is not None, bad
    return


def test_factory_passes_the_aspects_through() -> None:
    """create_result_streamer hands the caller's aspects to the streamer it creates."""
    aspects = AspectsStreaming(reconnect_on_failure=False)
    streamer = create_result_streamer(_make_info(), aspects=aspects)
    assert streamer.aspects is aspects
    assert streamer.reconnect_on_failure is False
    return
