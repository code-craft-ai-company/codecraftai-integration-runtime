"""
    .. module:: ccai.tests.singlehost.integrationruntime.results.concentrators.test_progressconcentrator_hardening
    :platform: Darwin, Linux, Unix, Windows
    :synopsis: Regression tests for the hardening of the ProgressConcentratorServer: no file
               serving, loopback default bind, the per-run access token of a non-loopback bind,
               POST request validation, and stopping the summary forwarder.

    Every listener in this module binds 127.0.0.1 on an ephemeral port.  The non-loopback
    access token is exercised on a server constructed with ``bind_and_activate=False``, which
    never binds or listens.

    .. moduleauthor:: CodeCraftX
"""

from typing import List

import http.client
import io
import json
import os
import shutil
import socket
import tempfile
import threading
import time
import unittest.mock

from http.server import BaseHTTPRequestHandler, HTTPServer

from ccai.testbase.results.model.forwardinginfo import ForwardingInfo

from ccai.integrationruntime.results.concentrators.progressconcentratorservice import (
    DEFAULT_SERVER_ADDRESS,
    MAX_PROGRESS_CONTENT_LENGTH,
    PROGRESS_TOKEN_ENVIRONMENT_VARIABLE,
    PROGRESS_TOKEN_HEADER,
    ProgressCallbackHandler,
    ProgressConcentratorServer,
    is_loopback_host
)


FAKE_MARKER = "FAKE-TOKEN-not-a-real-secret-41aa"

VALID_PROGRESS_DATA = {
    "id": "task-uuid-123",
    "category": "test-execution",
    "moniker": "test_module.test_function",
    "ptype": "Sequential",
    "range_min": "0",
    "range_max": "10",
    "position": "5",
    "status": "Running",
    "when": "2025-02-20T10:30:00.000000",
    "data": {"worker_id": "worker-1"}
}


class _StubRecorder:
    """ Provides the two recorder members the concentrator uses. """

    def __init__(self):
        self.progress = []
        return

    @property
    def summary(self) -> dict:
        rtnval = {"status": "running"}
        return rtnval

    def post_task_progress(self, items) -> None:
        self.progress.extend(items)
        return


class _MockWfile:
    """ Captures the response written by a handler. """

    def __init__(self):
        self._buffer = io.BytesIO()
        return

    def write(self, data):
        self._buffer.write(data)
        return

    def flush(self):
        return

    def get_value(self) -> bytes:
        rtnval = self._buffer.getvalue()
        return rtnval


def _start_concentrator(forwarding_info=None) -> ProgressConcentratorServer:
    server = ProgressConcentratorServer(recorder=_StubRecorder(), server_address=("127.0.0.1", 0),
                                        forwarding_info=forwarding_info)
    server.start()
    return server


def _raw_request(port: int, request: bytes, timeout: float = 2.0) -> bytes:
    """
        Sends a raw HTTP request and returns everything the server answers until it closes
        the connection or the timeout expires.
    """
    sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    try:
        sock.sendall(request)
        chunks = []
        try:
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                chunks.append(data)
        except socket.timeout:
            pass
    finally:
        sock.close()
    rtnval = b"".join(chunks)
    return rtnval


def _post_through_handler(server: ProgressConcentratorServer, content: bytes, headers: dict) -> bytes:
    """
        Runs ``do_POST`` of a :class:`ProgressCallbackHandler` against ``server`` without a
        socket and returns the response bytes.
    """
    wfile = _MockWfile()

    handler = ProgressCallbackHandler.__new__(ProgressCallbackHandler)
    handler.server = server
    handler.client_address = ("127.0.0.1", 12345)
    handler.rfile = io.BytesIO(content)
    handler.wfile = wfile
    handler.requestline = "POST / HTTP/1.1"
    handler.command = "POST"
    handler.path = "/"
    handler.request_version = "HTTP/1.1"
    handler.headers = http.client.HTTPMessage()
    for key, value in headers.items():
        handler.headers[key] = value

    handler.do_POST()

    rtnval = wfile.get_value()
    return rtnval


def _create_unbound_wildcard_server() -> ProgressConcentratorServer:
    """
        Creates a server configured for the non-loopback address 0.0.0.0 without binding
        or listening (``bind_and_activate=False``).
    """
    rtnval = ProgressConcentratorServer(recorder=_StubRecorder(), server_address=("0.0.0.0", 0),
                                        bind_and_activate=False)
    return rtnval


# ---------------------------------------------------------------------------
# MYT-006: only the progress endpoint is served, never the working directory
# ---------------------------------------------------------------------------


def test_concentrator_does_not_serve_working_directory_files() -> None:
    """GET and HEAD do not list or return the files of the working directory (MYT-006)."""
    workdir = tempfile.mkdtemp(prefix="concentrator-cwd-")
    with open(os.path.join(workdir, "credentials.yaml"), "w") as fh:
        fh.write("API_TOKEN=%s\n" % FAKE_MARKER)

    previous_cwd = os.getcwd()
    os.chdir(workdir)
    server = _start_concentrator()
    try:
        port = server.server_address[1]
        responses = []
        for method, path in (("GET", "/"), ("GET", "/credentials.yaml"), ("HEAD", "/credentials.yaml")):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request(method, path)
            resp = conn.getresponse()
            body = resp.read().decode("utf-8", "replace")
            conn.close()
            responses.append((resp.status, body))
    finally:
        server.stop(timeout=5.0)
        os.chdir(previous_cwd)
        shutil.rmtree(workdir, ignore_errors=True)

    for status, body in responses:
        assert status == 405, "expected 405, got %d" % status
        assert FAKE_MARKER not in body
        assert "credentials.yaml" not in body
    return


def test_default_server_address_is_loopback() -> None:
    """Without a server_address the concentrator binds the loopback interface (MYT-006, D10)."""
    server = ProgressConcentratorServer(recorder=_StubRecorder())
    try:
        bound_host = server.server_address[0]
        access_token = server.access_token
    finally:
        server.server_close()

    assert DEFAULT_SERVER_ADDRESS[0] == "127.0.0.1"
    assert bound_host == "127.0.0.1"
    assert access_token is None
    return


def test_is_loopback_host() -> None:
    """Loopback hosts are recognized; wildcard, routable and host names are not."""
    for host in ("127.0.0.1", "127.1.2.3", "localhost", "::1"):
        assert is_loopback_host(host), host
    for host in ("", "0.0.0.0", "::", "10.0.0.5", "127.example.com", "example.com"):
        assert not is_loopback_host(host), host
    return


# ---------------------------------------------------------------------------
# MYT-006 / MYT-661 (D28): a non-loopback bind requires the per-run access token
# ---------------------------------------------------------------------------


def test_non_loopback_server_generates_token_and_publishes_it() -> None:
    """A non-loopback server has a random token, published to child processes via the environment."""
    previous_value = os.environ.pop(PROGRESS_TOKEN_ENVIRONMENT_VARIABLE, None)
    try:
        server = _create_unbound_wildcard_server()
        try:
            access_token = server.access_token
            published_token = os.environ.get(PROGRESS_TOKEN_ENVIRONMENT_VARIABLE)
        finally:
            server.server_close()
        token_after_close = os.environ.get(PROGRESS_TOKEN_ENVIRONMENT_VARIABLE)
    finally:
        if previous_value is not None:
            os.environ[PROGRESS_TOKEN_ENVIRONMENT_VARIABLE] = previous_value

    assert access_token is not None and len(access_token) >= 32
    assert published_token == access_token
    assert token_after_close is None
    return


def test_non_loopback_server_tokens_differ_per_run() -> None:
    """Each non-loopback server gets its own token."""
    first = _create_unbound_wildcard_server()
    second = _create_unbound_wildcard_server()
    try:
        assert first.access_token != second.access_token
    finally:
        first.server_close()
        second.server_close()
    return


def test_non_loopback_post_without_token_is_401() -> None:
    """A progress POST without the token header is refused with 401 and not applied."""
    server = _create_unbound_wildcard_server()
    try:
        content = json.dumps(VALID_PROGRESS_DATA).encode('utf-8')
        response = _post_through_handler(server, content, {"Content-Length": str(len(content))})
        applied = len(server._recorder.progress)
    finally:
        server.server_close()

    assert response.split(b"\r\n")[0].split(b" ")[1] == b"401"
    assert applied == 0
    return


def test_non_loopback_post_with_wrong_token_is_401() -> None:
    """A progress POST with a wrong token is refused with 401."""
    server = _create_unbound_wildcard_server()
    try:
        content = json.dumps(VALID_PROGRESS_DATA).encode('utf-8')
        headers = {"Content-Length": str(len(content)), PROGRESS_TOKEN_HEADER: "not-the-token"}
        response = _post_through_handler(server, content, headers)
    finally:
        server.server_close()

    assert response.split(b"\r\n")[0].split(b" ")[1] == b"401"
    return


def test_non_loopback_post_with_token_is_applied() -> None:
    """A progress POST carrying the token is accepted and applied."""
    server = _create_unbound_wildcard_server()
    try:
        content = json.dumps(VALID_PROGRESS_DATA).encode('utf-8')
        headers = {"Content-Length": str(len(content)), PROGRESS_TOKEN_HEADER: server.access_token}
        response = _post_through_handler(server, content, headers)
        applied = len(server._recorder.progress)
    finally:
        server.server_close()

    assert response.split(b"\r\n")[0].split(b" ")[1] == b"200"
    assert applied == 1
    return


# ---------------------------------------------------------------------------
# MYT-661: POST request validation and error bodies
# ---------------------------------------------------------------------------


def test_post_error_response_does_not_contain_a_traceback() -> None:
    """A processing error answers 500 without the traceback and source paths of the server."""
    server = _start_concentrator()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        conn.request("POST", "/", body=b"{}", headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        body = resp.read().decode("utf-8", "replace")
        conn.close()
    finally:
        server.stop(timeout=5.0)

    assert resp.status == 500
    assert "Traceback" not in body
    assert "EXCEPTION:" in body
    return


def test_post_with_non_numeric_content_length_gets_a_400() -> None:
    """A Content-Length that is not a number is answered with 400."""
    server = _start_concentrator()
    try:
        reply = _raw_request(server.server_address[1],
                             b"POST / HTTP/1.1\r\nHost: x\r\nContent-Length: abc\r\n\r\n{}")
    finally:
        server.stop(timeout=5.0)

    assert b" 400 " in reply.split(b"\r\n")[0], reply[:80]
    return


def test_post_with_negative_content_length_gets_a_400() -> None:
    """A negative Content-Length is answered with 400 instead of reading until EOF."""
    server = _start_concentrator()
    try:
        reply = _raw_request(server.server_address[1],
                             b"POST / HTTP/1.1\r\nHost: x\r\nContent-Length: -1\r\n\r\n{}")
    finally:
        server.stop(timeout=5.0)

    assert b" 400 " in reply.split(b"\r\n")[0], reply[:80]
    return


def test_post_with_oversized_content_length_is_rejected_without_reading() -> None:
    """A Content-Length above the cap is answered with 413 without waiting for the body."""
    server = _start_concentrator()
    try:
        oversized = str(MAX_PROGRESS_CONTENT_LENGTH + 1).encode('ascii')
        reply = _raw_request(server.server_address[1],
                             b"POST / HTTP/1.1\r\nHost: x\r\nContent-Length: " + oversized + b"\r\n\r\n{}")
    finally:
        server.stop(timeout=5.0)

    assert b" 413 " in reply.split(b"\r\n")[0], reply[:80]
    return


# ---------------------------------------------------------------------------
# MYT-723: stopping the summary forwarder, logging HTTP error answers
# ---------------------------------------------------------------------------


class _CountingHandler(BaseHTTPRequestHandler):
    """ A monitoring endpoint stub that counts POSTs and answers 401. """

    posts: List[float] = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        _CountingHandler.posts.append(time.time())
        self.send_response(401)
        self.send_header("Content-Length", "0")
        self.end_headers()
        return

    def log_message(self, *args):
        return


def _start_monitoring_stub() -> HTTPServer:
    _CountingHandler.posts = []
    stub = HTTPServer(("127.0.0.1", 0), _CountingHandler)
    threading.Thread(target=stub.serve_forever, daemon=True).start()
    return stub


def test_stop_ends_forwarding_after_a_final_forward() -> None:
    """stop() forwards the summary once more, then the forwarder makes no further POSTs."""
    stub = _start_monitoring_stub()
    try:
        fwd = ForwardingInfo(forwarding_interval=60.0,
                             forwarding_url="http://127.0.0.1:%d/summary" % stub.server_address[1])
        server = _start_concentrator(fwd)

        deadline = time.time() + 5.0
        while len(_CountingHandler.posts) < 1 and time.time() < deadline:
            time.sleep(0.02)
        count_before_stop = len(_CountingHandler.posts)

        server.stop(timeout=5.0)
        count_after_stop = len(_CountingHandler.posts)
        forwarder_ended = server._forward_thread is None

        time.sleep(0.3)
        count_later = len(_CountingHandler.posts)
    finally:
        stub.shutdown()
        stub.server_close()

    assert count_before_stop == 1
    assert count_after_stop == 2, "no final forward on stop: %d" % count_after_stop
    assert forwarder_ended
    assert count_later == count_after_stop
    return


def test_forwarder_logs_http_error_responses() -> None:
    """An HTTP error answer of the monitoring endpoint is logged as a warning."""
    stub = _start_monitoring_stub()
    try:
        fwd = ForwardingInfo(forwarding_interval=0.05,
                             forwarding_url="http://127.0.0.1:%d/summary" % stub.server_address[1])
        server = ProgressConcentratorServer(recorder=_StubRecorder(), server_address=("127.0.0.1", 0),
                                            forwarding_info=fwd)
        server._logger = unittest.mock.MagicMock()
        server.start()
        try:
            deadline = time.time() + 5.0
            while server._logger.warning.call_count == 0 and time.time() < deadline:
                time.sleep(0.02)
            warning_count = server._logger.warning.call_count
        finally:
            server.stop(timeout=5.0)
    finally:
        stub.shutdown()
        stub.server_close()

    assert len(_CountingHandler.posts) > 0
    assert warning_count > 0, "401 responses were not logged"
    return
