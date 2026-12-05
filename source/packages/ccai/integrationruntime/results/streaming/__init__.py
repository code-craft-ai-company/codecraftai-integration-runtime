"""
    .. module:: ccai.integrationruntime.results.streaming
    :platform: Darwin, Linux, Unix, Windows
    :synopsis: Package for result streaming services.

    This package provides services for streaming test results to external
    services in real-time. It supports both REST endpoint streaming and
    WebSocket-based streaming.

    .. moduleauthor:: CodeCraftX
"""

from ccai.integrationruntime.results.streaming.aspectsstreaming import (
    AspectsStreaming,
    DEFAULT_STREAMING_ASPECTS
)
from ccai.integrationruntime.results.streaming.resultstreamer import (
    ResultStreamer,
    RestResultStreamer,
    WebSocketResultStreamer,
    create_result_streamer
)

__all__ = [
    "AspectsStreaming",
    "DEFAULT_STREAMING_ASPECTS",
    "ResultStreamer",
    "RestResultStreamer",
    "WebSocketResultStreamer",
    "create_result_streamer"
]
