"""
    .. module:: ccai.integrationruntime.results.streaming.aspectsstreaming
    :platform: Darwin, Linux, Unix, Windows
    :synopsis: AspectsStreaming, the behaviour parameters through which the application controls how a
               :class:`ResultStreamer` persists when sending a result fails.

    .. moduleauthor:: CodeCraftX
"""

__author__ = "CodeCraftX"
__copyright__ = "Copyright 2025, Code Craft AI LLC"
__credits__ = []


from typing import Iterable, Optional, Tuple, Type

from ccai.aspects.aspects import Aspects
from ccai.errors.exceptions import ConfigurationError, SemanticError


# The number of times a result is sent, counting the first send, when reconnecting on failure is enabled:
# the first send and one retry after a reconnect.
DEFAULT_STREAMING_MAX_ATTEMPTS = 2

# The send failures that make the streamer reconnect and re-send by default: any ``Exception``.
# ``ConfigurationError`` and ``SemanticError`` derive from ``BaseException`` and are never handled.
DEFAULT_STREAMING_CONNECTION_EXCEPTIONS: Tuple[Type[BaseException], ...] = (Exception,)


class AspectsStreaming(Aspects):
    """
        The behaviour parameters of a :class:`ResultStreamer` send.  When sending a result fails with an
        exception that is an instance of one of the ``allowed_connection_exceptions`` types and reconnecting is
        enabled, the streamer reconnects and sends the result again, up to ``max_attempts`` sends in all.  Any
        other failure, and the failure of the last attempt, propagates to the streamer's per-result error
        handling (``stats['errors']``, ``StreamingCallback.on_error`` and the error log).

        ``reconnect_on_failure`` enables reconnecting.  ``None``, the default, defers to the deprecated
        ``StreamingInfo.reconnect_on_failure`` flag, so a streamer created without aspects keeps the behaviour
        that flag selected; ``True`` or ``False`` overrides the flag.
    """

    def __init__(self, *,
                 reconnect_on_failure: Optional[bool] = None,
                 max_attempts: int = DEFAULT_STREAMING_MAX_ATTEMPTS,
                 allowed_connection_exceptions: Iterable[Type[BaseException]] = DEFAULT_STREAMING_CONNECTION_EXCEPTIONS,
                 logger_name: Optional[str] = None) -> None:
        """
            Initializes and freezes the aspects.

            :param reconnect_on_failure: Whether a failed send reconnects and is retried; ``None`` defers to
                                         ``StreamingInfo.reconnect_on_failure`` (deprecated).
            :param max_attempts: The number of sends of one result, counting the first, when reconnecting is
                                 enabled.  ``1`` sends once.
            :param allowed_connection_exceptions: The exception types for which a failed send reconnects and
                                                  is retried.  ``()`` retries nothing.
            :param logger_name: Optional logger name, as defined by :class:`Aspects`.

            :raises SemanticError: If a value has the wrong type or ``allowed_connection_exceptions`` covers
                                   ``ConfigurationError`` or ``SemanticError``, which are never handled.
        """
        super().__init__(max_attempts=max_attempts, logger_name=logger_name)
        self.reconnect_on_failure = reconnect_on_failure
        self.allowed_connection_exceptions = tuple(allowed_connection_exceptions)
        self._validate()
        self.freeze()
        return

    def _validate(self) -> None:
        if self.reconnect_on_failure is not None and not isinstance(self.reconnect_on_failure, bool):
            raise SemanticError("AspectsStreaming: 'reconnect_on_failure' must be None, True or False, got {!r}".format(
                self.reconnect_on_failure))
        if not isinstance(self.max_attempts, int) or isinstance(self.max_attempts, bool) or self.max_attempts < 1:
            raise SemanticError("AspectsStreaming: 'max_attempts' must be an integer of at least 1, got {!r}".format(
                self.max_attempts))
        for exc_type in self.allowed_connection_exceptions:
            if not isinstance(exc_type, type) or not issubclass(exc_type, BaseException):
                raise SemanticError("AspectsStreaming: 'allowed_connection_exceptions' must hold exception types, "
                                    "got {!r}".format(exc_type))
            if issubclass(ConfigurationError, exc_type) or issubclass(SemanticError, exc_type):
                raise SemanticError("AspectsStreaming: 'allowed_connection_exceptions' may not cover "
                                    "ConfigurationError or SemanticError, got {}".format(exc_type.__name__))
        return

    def __repr__(self) -> str:
        rtnval = "AspectsStreaming(reconnect_on_failure={!r}, max_attempts={!r}, allowed_connection_exceptions={!r})".format(
            self.reconnect_on_failure, self.max_attempts, self.allowed_connection_exceptions)
        return rtnval


DEFAULT_STREAMING_ASPECTS = AspectsStreaming()


__all__ = ["AspectsStreaming", "DEFAULT_STREAMING_ASPECTS", "DEFAULT_STREAMING_CONNECTION_EXCEPTIONS",
           "DEFAULT_STREAMING_MAX_ATTEMPTS"]
