"""
    .. module:: ccai.integrationruntime.results.concentrators.progressconcentratorservice
    :platform: Darwin, Linux, Unix, Windows
    :synopsis: Module for progressconcentratorservice.

    .. moduleauthor:: Myron Walker <myron.walker@gmail.com>
"""



__author__ = "Myron Walker"
__copyright__ = "Copyright 2025, Code Craft AI LLC"
__credits__ = []

from typing import Any, Optional, Tuple

import hmac
import json
import re
import requests
import os
import secrets
import threading
import time
import traceback

from datetime import datetime
from socketserver import ThreadingMixIn
from http.server import HTTPServer, SimpleHTTPRequestHandler

# Type alias for server address - compatible with all Python versions
ServerAddress = Tuple[str, int]

# Bound the summary-forwarding POST so an unresponsive monitoring endpoint cannot
# wedge the forwarder daemon thread indefinitely.
FORWARDING_POST_TIMEOUT_SECONDS = 30

# The concentrator listens on the loopback interface unless the caller asks for another address.
DEFAULT_SERVER_ADDRESS: ServerAddress = ("127.0.0.1", 0)

# A concentrator bound to a non-loopback address generates a random access token for the run.  Every
# progress POST must carry it in this header (401 without it).  The token is published to child
# processes through the environment variable below.
PROGRESS_TOKEN_HEADER = "X-CCAI-Progress-Token"
PROGRESS_TOKEN_ENVIRONMENT_VARIABLE = "CCAI_PROGRESS_TOKEN"

# The largest progress postback body that is read; a progress record is a small JSON document.
MAX_PROGRESS_CONTENT_LENGTH = 1024 * 1024

from ccai.xmodules.xlogging.enhancedloggers import getEnhancedLogger

from ccai.testbase.results.model.forwardinginfo import ForwardingInfo
from ccai.testbase.results.model.progressinfo import ProgressInfo
from ccai.testbase.results.recorders.resultrecorder import ResultRecorder


class SummaryJsonEncoder(json.JSONEncoder):
    """
        A custom JSON encoder that extends :class:`json.JSONEncoder` to handle datetime
        serialization for summary forwarding operations.

        This encoder converts datetime objects to ISO 8601 formatted strings, enabling
        proper JSON serialization of summary data that contains timestamp fields.

        The encoder is used internally by the :class:`ProgressConcentratorServer` when
        forwarding aggregated summaries to external monitoring services.
    """

    def default(self, obj) -> Any:
        """
            Converts non-serializable objects to JSON-compatible representations.

            This method overrides the base :class:`json.JSONEncoder.default` method to
            provide custom serialization for datetime objects. All other object types
            are delegated to the parent class implementation.

            :param obj: The object to serialize to a JSON-compatible format.

            :returns: An ISO 8601 formatted string if obj is a datetime, otherwise
                      delegates to the parent class default method.

            :raises: TypeError if the object is not serializable and the parent
                     class cannot handle it.
        """

        cval = None

        if isinstance(obj, datetime):
            cval = obj.isoformat()
        else:
            cval = json.JSONEncoder.default(self, obj)

        return cval


class ProgressCallbackHandler(SimpleHTTPRequestHandler):
    """
        An HTTP request handler that processes incoming POST requests containing progress
        information from remote test workers.

        The :class:`ProgressCallbackHandler` inherits from :class:`SimpleHTTPRequestHandler`
        and implements the do_POST method to receive JSON-encoded progress updates. Each
        progress update is deserialized into a :class:`ProgressInfo` object and forwarded
        to the parent :class:`ProgressConcentratorServer` for aggregation.

        This handler is designed to be used with the :class:`ProgressConcentratorServer`
        which provides concurrent request handling through the :class:`ThreadingMixIn`.
        Multiple workers can submit progress updates simultaneously, with each request
        being processed in a separate thread.

        Only the progress POST endpoint is served.  GET and HEAD are answered with
        405 so nothing from the working directory of the process is ever served.

        Response Codes:
            - 200 OK: Progress update was successfully processed or no content was provided
            - 400 Bad Request: The Content-Length header is not a non-negative integer
            - 401 Unauthorized: The server requires an access token and the request does not carry it
            - 405 Method Not Allowed: A GET or HEAD request
            - 413 Payload Too Large: The Content-Length is above ``MAX_PROGRESS_CONTENT_LENGTH``
            - 500 Internal Server Error: An exception occurred during processing; the traceback
              is logged by the server and only the exception type and message are returned

        Expected JSON Payload Format::

            {
                "id": "task-uuid-123",
                "category": "test-execution",
                "moniker": "test_module.test_function",
                "ptype": "Sequential",
                "range_min": "0",
                "range_max": "10",
                "position": "5",
                "status": "Running",
                "when": "2025-02-20T10:30:00.000000",
                "data": {...}
            }
    """

    def do_GET(self):
        """
            Refuses GET requests; the handler serves only the progress POST endpoint
            and never the files of the working directory.
        """
        self._send_plain_response(405, "Only POST progress updates are accepted.", allow="POST")
        return

    def do_HEAD(self):
        """
            Refuses HEAD requests; the handler serves only the progress POST endpoint.
        """
        self._send_plain_response(405, "Only POST progress updates are accepted.", allow="POST", include_body=False)
        return

    def _send_plain_response(self, code: int, text: str, allow: Optional[str] = None, include_body: bool = True):
        """
            Sends a complete response with a short plain text body.

            :param code: The HTTP status code.
            :param text: The body text.
            :param allow: An optional value for the 'Allow' header.
            :param include_body: False to send only the headers (HEAD requests).
        """
        body_bytes = text.encode('utf-8')
        self.send_response(code)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body_bytes)))
        if allow is not None:
            self.send_header("Allow", allow)
        self.end_headers()
        if include_body:
            self.wfile.write(body_bytes)
        return

    def do_POST(self):
        """
            Handles incoming HTTP POST requests containing progress update data.

            This method reads the request body when a content-length header is present,
            parses the JSON payload, creates a :class:`ProgressInfo` object from the
            data, and delegates the progress update to the server's update_task_progress
            method.

            The method implements robust error handling to ensure the server remains
            stable even when receiving malformed requests. All exceptions during
            processing are caught and returned as 500 error responses with detailed
            traceback information.

            Response Behavior:
                - If content-length is missing: Returns 200 OK without processing
                - If JSON parsing succeeds: Returns 200 OK after updating progress
                - If any exception occurs: Returns 500 with error message and traceback

            :returns: None. Response is sent directly to the client via inherited methods.
        """

        # ERROR HANDLING PATTERN:
        # We use a sentinel variable (errmsg) to track error state throughout processing.
        # This allows us to attempt all processing steps and collect error information
        # before deciding on the response code. If errmsg remains None, processing succeeded.
        errmsg = None

        # AUTHENTICATION: a concentrator bound to a non-loopback address requires the per-run
        # access token before anything is read from the request.
        server: ProgressConcentratorServer = self.server
        access_token = getattr(server, "access_token", None)
        if access_token is not None:
            presented_token = self.headers.get(PROGRESS_TOKEN_HEADER, "")
            if not hmac.compare_digest(presented_token.encode('utf-8'), access_token.encode('utf-8')):
                self.close_connection = True
                self._send_plain_response(401, "A valid %s header is required." % PROGRESS_TOKEN_HEADER)
                return

        # Only process requests that have a content-length header.
        # Requests without content-length are treated as no-ops and return 200 OK.
        # This handles edge cases like health checks or empty POST requests gracefully.
        if 'content-length' in self.headers:

            content_length = self.headers["content-length"].strip()

            # Validate the length before reading: a value that is not a non-negative integer, or
            # one above the cap, is refused without reading the body.
            if content_length and re.fullmatch(r"[0-9]+", content_length) is None:
                self.close_connection = True
                self._send_plain_response(400, "Invalid Content-Length header.")
                return

            length = int(content_length) if content_length else 0

            if length > MAX_PROGRESS_CONTENT_LENGTH:
                self.close_connection = True
                self._send_plain_response(413, "The progress postback is larger than %d bytes." % MAX_PROGRESS_CONTENT_LENGTH)
                return

            if length:
                # ERROR HANDLING: Wrap all processing in try/except to ensure server stability.
                # Any exception during JSON parsing, ProgressInfo creation, or progress update
                # is caught and converted to a 500 error response with full traceback.
                # This prevents malformed requests from crashing the server thread.
                try:
                    # Step 1: Read raw bytes from request body
                    content = self.rfile.read(length)
                    
                    # Step 2: Parse JSON - may raise json.JSONDecodeError for malformed JSON
                    data = json.loads(content)

                    # Step 3: Deserialize to ProgressInfo - may raise if required fields missing
                    progress = ProgressInfo.from_dict(data)
                    
                    # Step 4: Delegate to server for thread-safe aggregation
                    # The server's update_task_progress method handles concurrent access
                    server: ProgressConcentratorServer = self.server
                    server.update_task_progress(progress)

                except Exception as perr:
                    # ERROR HANDLING: Log the full traceback locally for debugging and return
                    # only the exception type and message to the sender, never the traceback
                    # with the source paths of this process.
                    getEnhancedLogger().error("Error processing progress postback.%s%s" % (
                        os.linesep, traceback.format_exc()))

                    errmsg_msg_lines = [
                        "Error processing progress postback.",
                        "EXCEPTION:",
                        "%s: %s" % (type(perr).__name__, perr)
                    ]
                    errmsg = os.linesep.join(errmsg_msg_lines)

        # RESPONSE HANDLING: Send appropriate HTTP response based on processing outcome.
        # Success (errmsg is None) returns 200 OK; failure returns 500 with error details.
        if not errmsg:
            self.send_response(200, message=None)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
        else:
            # Include error message in 500 response for client-side debugging.
            # Only use the first line of the error message to avoid HTTP header injection
            # Make sure it only contains latin-1 characters or encode it safely
            safe_msg = errmsg_msg_lines[0].encode('latin-1', 'replace').decode('latin-1')
            self.send_response(500, message=safe_msg)
            self.send_header("Content-Type", "text/plain")
            
            # Send the full error message in the response body
            body_bytes = errmsg.encode('utf-8')
            self.send_header("Content-Length", str(len(body_bytes)))
            self.end_headers()
            self.wfile.write(body_bytes)

        return


class ProgressConcentratorServer(ThreadingMixIn, HTTPServer):
    """
        A threaded HTTP server that receives progress callbacks from remote test workers
        and aggregates them into a central :class:`ResultRecorder`.

        The :class:`ProgressConcentratorServer` combines :class:`ThreadingMixIn` with
        :class:`HTTPServer` to provide concurrent request handling capabilities. This
        allows multiple remote workers to submit progress updates simultaneously without
        blocking each other.

        The server provides two main functions:

        1. **Progress Collection**: Accepts HTTP POST requests containing JSON-encoded
           progress updates from remote workers and routes them to the ResultRecorder
           for aggregation.

        2. **Summary Forwarding**: Optionally runs a background thread that periodically
           retrieves the aggregated summary from the ResultRecorder and forwards it to
           external monitoring services via HTTP POST.

        Thread Architecture:
            - Server Thread ('prog-concentrator'): Daemon thread running serve_forever()
              to accept incoming connections
            - Forwarding Thread ('prog-forwarder'): Optional daemon thread that periodically
              forwards summaries to external services
            - Request Threads: Spawned by ThreadingMixIn for each incoming request

        The server uses gate events for thread synchronization to ensure the start()
        method does not return until all threads are ready to process requests.

        Example Usage::

            from ccai.testbase.results.model.forwardinginfo import ForwardingInfo
            from ccai.testbase.results.concentrators.progressconcentratorservice import (
                ProgressConcentratorServer
            )

            # Configure forwarding (optional)
            forwarding_info = ForwardingInfo(
                forwarding_interval=5.0,
                forwarding_url="https://monitoring.example.com/api/progress",
                forwarding_headers={"Authorization": "Bearer token123"}
            )

            # Create and start concentrator (loopback; omit server_address for an ephemeral port)
            server = ProgressConcentratorServer(
                recorder=result_recorder,
                server_address=("127.0.0.1", 8080),
                forwarding_info=forwarding_info
            )
            server.start()

            ...

            server.stop()

        Remote Workers:
            The server listens on the loopback interface by default.  When it is bound to a
            non-loopback address (for example ("0.0.0.0", 8080)) it generates a random access
            token for the run, publishes it in the ``CCAI_PROGRESS_TOKEN`` environment variable
            so the child processes it starts inherit it, and answers 401 to any progress POST
            that does not carry it in the ``X-CCAI-Progress-Token`` header.
    """

    # Increase the listen backlog to handle high concurrency and prevent 'Connection reset by peer'
    request_queue_size = 128


    def __init__(self, recorder: ResultRecorder, server_address: Optional[ServerAddress] = None, forwarding_info: Optional[ForwardingInfo] = None,
                bind_and_activate: bool = True) -> None:
        """
            Initializes a new ProgressConcentratorServer instance.

            :param recorder: The :class:`ResultRecorder` instance to aggregate progress into.
                             All progress updates received by this server will be forwarded
                             to this recorder's post_task_progress method.
            :param server_address: A tuple of (host, port) specifying the address to bind to.
                                   Defaults to ("127.0.0.1", 0), the loopback interface on an
                                   ephemeral port.  A non-loopback address such as "0.0.0.0"
                                   makes the server require a per-run access token on every
                                   progress POST (see :attr:`access_token`).
            :param forwarding_info: Optional :class:`ForwardingInfo` configuration for periodic
                                    summary forwarding. If provided, a forwarding thread will
                                    be started when start() is called.
            :param bind_and_activate: If True (default), the server will bind to the address
                                      and activate immediately upon construction.

            :returns: None
        """

        self._recorder = recorder
        self._forwarding_info = forwarding_info

        if server_address is None:
            server_address = DEFAULT_SERVER_ADDRESS

        # A non-loopback bind is reachable from other hosts, so progress postbacks must carry
        # a per-run random token.  It is published through the environment for child processes.
        self._access_token = None
        if not is_loopback_host(server_address[0]):
            self._access_token = secrets.token_urlsafe(32)

        super().__init__(server_address, ProgressCallbackHandler, bind_and_activate)

        if self._access_token is not None:
            os.environ[PROGRESS_TOKEN_ENVIRONMENT_VARIABLE] = self._access_token

        self._forward_thread = None
        self._forwarding_running = False
        self._forwarding_wake = threading.Event()
        self._forward_on_exit = False

        self._server_thread = None
        self._server_running = False

        self._logger = getEnhancedLogger()

        return

    @property
    def access_token(self) -> Optional[str]:
        """
            The per-run access token that progress POST requests must carry in the
            ``X-CCAI-Progress-Token`` header, or None when the server is bound to a
            loopback address and no token is required.
        """
        return self._access_token

    def stop(self, timeout: Optional[float] = None):
        """
            Stops the server: ends the summary forwarding thread after one final forward of
            the summary, stops serving requests and closes the listening socket.

            :param timeout: The maximum number of seconds to wait for each thread to end;
                            None waits until it has ended.

            :returns: None
        """

        if self._forward_thread is not None:
            # Wake the forwarding thread from its interval wait so it performs the final
            # forward and exits.
            self._forward_on_exit = True
            self._forwarding_running = False
            self._forwarding_wake.set()
            self._forward_thread.join(timeout)
            self._forward_thread = None

        if self._server_thread is not None:
            self.shutdown()
            self._server_thread.join(timeout)
            self._server_thread = None

        self._server_running = False

        self.server_close()

        return

    def server_close(self):
        """
            Closes the listening socket and withdraws the access token of this server from
            the process environment.

            :returns: None
        """
        super().server_close()

        if self._access_token is not None and os.environ.get(PROGRESS_TOKEN_ENVIRONMENT_VARIABLE) == self._access_token:
            del os.environ[PROGRESS_TOKEN_ENVIRONMENT_VARIABLE]

        return

    def start(self):
        """
            Starts the server and optional forwarding threads.

            This method initiates the server's request handling thread and, if forwarding
            configuration was provided, also starts the summary forwarding thread. The
            method uses gate events to synchronize thread startup and does not return
            until all threads signal readiness.

            Thread Startup Order:
                1. If forwarding_info is configured, start the forwarding thread first
                   and wait for it to signal readiness via its gate event
                2. Start the server thread and wait for it to signal readiness
                3. Return to caller once all threads are running

            Both threads are created as daemon threads, meaning they will be automatically
            terminated when the main process exits.

            :returns: None
        """
        
        # THREAD SYNCHRONIZATION - GATE PATTERN:
        # We use threading.Event objects as "gates" to synchronize thread startup.
        # The pattern ensures the start() method does not return until child threads
        # are fully initialized and ready to process work. This prevents race conditions
        # where callers might try to use the server before it's ready.
        #
        # Gate Pattern Flow:
        # 1. Create Event and clear it (gate is "closed")
        # 2. Pass gate to child thread
        # 3. Child thread performs initialization
        # 4. Child thread calls gate.set() to "open" the gate
        # 5. Parent thread's gate.wait() returns, confirming child is ready

        # Start forwarding thread first if forwarding is configured.
        # This ensures summary forwarding is operational before we start accepting
        # progress updates from workers.
        if self._forwarding_info is not None:
            # Create gate event for forwarding thread synchronization
            fwd_gate = threading.Event()
            fwd_gate.clear()  # Ensure gate starts in "closed" state
            
            # Create forwarding thread as daemon so it auto-terminates on process exit.
            # Thread name 'prog-forwarder' aids in debugging and thread identification.
            self._forward_thread = threading.Thread(target=self._forwarding_thread_entry, name='prog-forwarder', args=(fwd_gate,), daemon=True)
            self._forward_thread.start()

            # SYNCHRONIZATION POINT: Block until forwarding thread signals ready.
            # This ensures the forwarding loop is running before we proceed.
            fwd_gate.wait()

        # Create gate event for server thread synchronization
        svr_gate = threading.Event()
        svr_gate.clear()  # Ensure gate starts in "closed" state

        # Set running flag before starting thread to indicate intent to run
        self._server_running = True
        
        # Create server thread as daemon so it auto-terminates on process exit.
        # Thread name 'prog-concentrator' aids in debugging and thread identification.
        self._server_thread = threading.Thread(target=self._service_thread_entry, name='prog-concentrator', args=(svr_gate,), daemon=True)
        self._server_thread.start()

        # SYNCHRONIZATION POINT: Block until server thread signals ready.
        # This ensures serve_forever() is running and accepting connections
        # before we return to the caller.
        svr_gate.wait()

        return
    
    def _forwarding_thread_entry(self, start_gate: threading.Event):
        """
            Entry point for the summary forwarding thread.

            This method runs the forwarding loop that periodically retrieves the summary
            from the recorder and POSTs it to the configured forwarding URL. The loop
            continues while _forwarding_running is True.

            The method handles exceptions gracefully to ensure the forwarding thread
            continues operating even when network errors or HTTP failures occur. All
            exceptions are logged but do not terminate the thread.

            :param start_gate: A :class:`threading.Event` used to signal to the caller
                               that the forwarding thread has started and is ready.

            :returns: None
        """
        
        # FORWARDING LOOP INITIALIZATION:
        # Set the running flag to True to enable the forwarding loop.
        # This flag can be set to False externally to gracefully stop forwarding.
        self._forwarding_running = True

        # HEADER CONFIGURATION:
        # Build the HTTP headers for forwarding requests. Start with the required
        # Content-Type header for JSON payloads, then merge any custom headers
        # provided in the forwarding configuration (e.g., Authorization tokens).
        headers = {
            "Content-Type": "application/json"
        }

        # Extract forwarding configuration for use in the loop.
        # These values are read once at startup for efficiency.
        forwarding_interval = self._forwarding_info.forwarding_interval
        forwarding_url = self._forwarding_info.forwarding_url
        forwarding_headers = self._forwarding_info.forwarding_headers

        # Merge custom headers if provided. This allows callers to add
        # authentication headers, correlation IDs, or other custom headers.
        if forwarding_headers is not None:
            headers.update(forwarding_headers)

        # GATE PATTERN - SIGNAL READY:
        # Signal to the parent thread (start() method) that initialization is complete
        # and the forwarding loop is about to begin. This allows start() to return
        # knowing that forwarding is operational.
        start_gate.set()

        # FORWARDING LOOP:
        # Continuously forward summaries to the external service at the configured interval.
        # The loop runs until _forwarding_running is set to False (e.g., during shutdown).
        # When stop() ends the loop, one final pass forwards the completed summary.
        while True:

            final_pass = not self._forwarding_running
            if final_pass and not self._forward_on_exit:
                break

            # ERROR HANDLING - RESILIENT LOOP:
            # Wrap the entire loop iteration in try/except to ensure the forwarding
            # thread never terminates due to transient errors. Network failures,
            # HTTP errors, or serialization issues are logged but don't stop forwarding.
            # This is critical for maintaining monitoring connectivity during test runs.
            try:
                # THREAD-SAFE SUMMARY ACCESS:
                # Retrieve a deep copy of the current summary from the recorder.
                # The recorder's summary property uses locking to ensure we get
                # a consistent snapshot even while other threads update progress.
                summary = self._recorder.summary

                # SERIALIZATION AND FORWARDING:
                # Serialize the summary to JSON using our custom encoder that handles
                # datetime objects, then POST to the configured monitoring endpoint.
                summary_json = json.dumps(summary, cls=SummaryJsonEncoder)
                response = requests.post(forwarding_url, data=summary_json, headers=headers, timeout=FORWARDING_POST_TIMEOUT_SECONDS)

                # An HTTP error answer (for example 401 for an expired token) is a failed forward.
                status_code = getattr(response, "status_code", None)
                if isinstance(status_code, int) and status_code >= 400:
                    self._logger.warning(f"Forwarding progress to {forwarding_url} failed with HTTP status {status_code}.")

            except (requests.exceptions.ConnectionError, requests.exceptions.RetryError) as err:
                # ERROR HANDLING - LOG AND CONTINUE:
                # Log connection errors as warnings without full tracebacks to avoid spamming
                # the console, particularly during integration tests that simulate failures.
                self._logger.warning(f"Connection error while forwarding progress: {err}")
                
            except Exception:
                # ERROR HANDLING - LOG AND CONTINUE:
                # Log the full exception traceback for debugging other types of errors, but don't re-raise.
                # The loop continues to the next iteration, ensuring forwarding
                # resumes after transient failures (network issues, service outages, etc.).
                errmsg = traceback.format_exc()
                self._logger.error(errmsg)

            finally:
                # INTERVAL SLEEP:
                # Wait for the configured interval before the next forward.
                # This controls the frequency of summary updates to external services.
                if self._forwarding_running:
                    self._forwarding_wake.wait(forwarding_interval)

            if final_pass:
                break

        return

    def _service_thread_entry(self, start_gate: threading.Event):
        """
            Entry point for the HTTP server thread.

            This method sets the server_running flag, signals readiness via the gate
            event, and then enters the serve_forever loop to accept and handle incoming
            HTTP connections.

            :param start_gate: A :class:`threading.Event` used to signal to the caller
                               that the server thread has started and is ready to accept
                               connections.

            :returns: None
        """
        
        # SERVER THREAD INITIALIZATION:
        # Set the running flag to indicate the server is operational.
        # This flag can be checked by other components to verify server status.
        self._server_running = True

        # GATE PATTERN - SIGNAL READY:
        # Signal to the parent thread (start() method) that the server thread
        # has initialized and is about to enter serve_forever(). This allows
        # start() to return knowing the server is ready to accept connections.
        # Note: We signal BEFORE serve_forever() because serve_forever() blocks.
        start_gate.set()

        # HTTP SERVER LOOP:
        # Enter the blocking serve_forever() loop provided by HTTPServer.
        # This method handles incoming connections and spawns handler threads
        # (via ThreadingMixIn) for each request. The loop runs until
        # shutdown() is called on the server.
        self.serve_forever()

        return

    def update_task_progress(self, progress: ProgressInfo):
        """
            Updates the task progress in the associated ResultRecorder.

            This method is called by :class:`ProgressCallbackHandler` instances when
            they receive valid progress updates from remote workers. The method
            delegates to the recorder's post_task_progress method, which handles
            thread-safe updates to the running tasks dictionary.

            This method is thread-safe and can be called concurrently from multiple
            request handler threads.

            :param progress: A :class:`ProgressInfo` object containing the progress
                             update data received from a remote worker.

            :returns: None
        """
        # THREAD-SAFE DELEGATION:
        # Delegate to the recorder's post_task_progress method, which uses
        # internal locking to ensure thread-safe updates to the running_tasks
        # dictionary. Multiple request handler threads can call this method
        # concurrently without data corruption.
        # 
        # The progress is wrapped in a list because post_task_progress accepts
        # a list of ProgressInfo objects for batch processing efficiency.
        self._recorder.post_task_progress([progress])
        return


def is_loopback_host(host: str) -> bool:
    """
        Determines if a bind host names the loopback interface.  An empty host (all
        interfaces) and any host name other than 'localhost' are not loopback.

        :param host: The host part of a server address.

        :returns: True if the host is 'localhost', '::1' or an address in 127.0.0.0/8.
    """
    rtnval = False

    host_lower = host.strip().lower()
    if host_lower in ("localhost", "::1"):
        rtnval = True
    elif re.fullmatch(r"127\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}", host_lower) is not None:
        rtnval = True

    return rtnval
