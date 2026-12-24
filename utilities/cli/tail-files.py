# Copyright (c) 2025-2026 McIndi Solutions, LLC
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

"""A CLI program to tail a file and create events in delve
through the delve REST API.
"""
import os
import sys
import math
import signal
import glob
import json
import queue
import atexit
import hashlib
import getpass
import logging
import logging.config
import argparse
import threading
from pathlib import Path
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import multiprocessing
from time import (
    time,
    sleep,
    monotonic,
)

import requests

HERE = Path(__file__).parent.parent.absolute()
DATA_DIRECTORY = HERE / "_data"
LOG_DIRECTORY = HERE / "log"


class ClientCredentialsAuth(requests.auth.AuthBase):
    """requests auth that attaches a Keycloak client-credentials bearer token.

    Used by the Delve audit feed shippers: instead of a static Basic credential
    they present a short-lived access token from the ``delve-ingest`` client.
    The token is fetched lazily, cached, and refreshed just before expiry, so it
    keeps working across the multiprocessing sender's lifetime without a
    long-lived secret on the wire. Refresh is guarded by a lock because the
    auth callable runs per-request.
    """

    def __init__(self, token_url, client_id, client_secret, verify=True, leeway=30):
        self._token_url = token_url
        self._client_id = client_id
        self._client_secret = client_secret
        self._verify = verify
        self._leeway = leeway
        self._lock = threading.Lock()
        self._token = None
        self._expiry = 0.0

    def _fetch(self):
        response = requests.post(
            self._token_url,
            data={
                "grant_type": "client_credentials",
                "client_id": self._client_id,
                "client_secret": self._client_secret,
            },
            verify=self._verify,
            timeout=30,
            # A 307 or 308 would send the client secret to wherever the issuer points.
            allow_redirects=False,
        )
        if 300 <= response.status_code < 400:
            raise requests.HTTPError(
                f"Token endpoint answered {response.status_code} (a redirect). "
                f"Redirects are not followed, so the client secret is not sent elsewhere. "
                f"Check the token URL.",
                response=response,
            )
        response.raise_for_status()
        payload = response.json()
        self._token = payload["access_token"]
        # Refresh a little before the issuer-stated lifetime elapses.
        self._expiry = time() + float(payload.get("expires_in", 60))

    def _valid_token(self):
        with self._lock:
            if not self._token or time() >= (self._expiry - self._leeway):
                self._fetch()
            return self._token

    def __call__(self, request):
        request.headers["Authorization"] = f"Bearer {self._valid_token()}"
        return request

def parse_argv(argv):
    parser = argparse.ArgumentParser(
        description="Create events through the Delve REST API",
    )
    parser.add_argument(
        "--server",
        default="http://localhost:8000",
        help="The scheme, host and port of the server (ie. http://localhost:8000)"
    )
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help="If specified, TLS hostname verification will be disabled"
    )
    parser.add_argument(
        "-i",
        "--index",
        default="default",
        help="The index in which to store the event",
    )
    parser.add_argument(
        "-H",
        "--host",
        default="localhost",
        help="The host to associate with the event",
    )
    # parser.add_argument(
    #     "-s",
    #     "--source",
    #     default="user",
    #     help="The source to associate with the event",
    # )
    parser.add_argument(
        "-t",
        "--sourcetype",
        default="plaintext",
        help="The sourcetype to associate with the event (also controls field "
            "extraction)",
    )
    parser.add_argument(
        "-u",
        "--username",
        help="The username to use for authentication (if omitted, you will be "
            "prompted)",
    )
    parser.add_argument(
        "-p",
        "--password",
        help="The password to use for authentication (if omitted, you will "
            "be prompted)",
    )
    parser.add_argument(
        "--auth",
        choices=("basic", "bearer"),
        default="basic",
        help="Authentication mode. 'basic' uses --username/--password; 'bearer' "
            "fetches a Keycloak client-credentials token (--token-url, "
            "--client-id, --client-secret[-file]).",
    )
    parser.add_argument(
        "--token-url",
        help="OIDC token endpoint for --auth bearer "
            "(e.g. https://host/realms/armory/protocol/openid-connect/token).",
    )
    parser.add_argument(
        "--client-id",
        help="OIDC client id for --auth bearer.",
    )
    parser.add_argument(
        "--client-secret",
        help="OIDC client secret for --auth bearer. Prefer --client-secret-file "
            "or the DELVE_INGEST_CLIENT_SECRET env var to keep it off argv.",
    )
    parser.add_argument(
        "--client-secret-file",
        type=Path,
        help="Path to a file containing the OIDC client secret for --auth bearer.",
    )
    parser.add_argument(
        "--ca-file",
        type=Path,
        help="CA bundle used to verify TLS for both the Delve server and the "
            "token endpoint. Overrides system trust; ignored with --no-verify.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
    )
    parser.add_argument(
        "-l",
        "--log-file",
        type=Path,
        default=LOG_DIRECTORY / "tail-files.log",
    )
    parser.add_argument(
        "-d",
        "--delay",
        type=int,
        default=1,
        help="The number of seconds to sleep between passes over the "
            "monitored files when none of them have new data",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=1_000,
        help="The number of events to send to the delve server per request",
    )
    parser.add_argument(
        "--max-queue-size",
        type=int,
        default=10_000,
        help="The max number of events waiting to be uploaded to delve",
    )
    # parser.add_argument(
    #     "-w",
    #     "--workers",
    #     type=int,
    #     default=cpu_count(),
    #     help="The number of workers to perform uploads",
    # )
    # parser.add_argument(
    #     "--event-regex",
    #     help="A regular expression to parse the file into events. Should match each event in its entirety"
    # )
    parser.add_argument(
        "patterns",
        nargs=argparse.REMAINDER,
        help="Glob patterns matching files to monitor "
             "(You might need to quote this to prevent shell expansion)",
    )
    args = parser.parse_args(argv)
    return args

def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    args = parse_argv(argv)

    # CONFIGURE LOGGING
    log_level = 50 - (args.verbose * 10)
    log_file = args.log_file
    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": True,
            "formatters": {
                "verbose": {
                    "class": "pythonjsonlogger.jsonlogger.JsonFormatter",
                    "format": '%(levelname)s %(name)s %(asctime)s %(module)s %(lineno)s %(process)d %(thread)d %(message)s',
                },
                "simple": {
                    "class": "pythonjsonlogger.jsonlogger.JsonFormatter",
                    "format": "%(levelname)s %(message)s",
                },
            },
            "handlers": {
                "file": {
                    "level": log_level,
                    "class": "logging.handlers.RotatingFileHandler",
                    "filename": str(log_file.absolute()),
                    "mode": "a",
                    "maxBytes": 5242880,
                    "backupCount": 10,
                    "formatter": "verbose",
                    # "delay": True,
                },
                "console": {
                    "class": "logging.StreamHandler",
                    "level": log_level,
                    "formatter": "simple",
                },
            },
            "loggers": {
                f"{__name__}": {
                    "handlers": ["file", "console"],
                    "level": log_level,
                },
            }
        }
    )

    log = logging.getLogger(__name__)

    # VALIDATE AND LOG ARGUMENTS
    server = args.server
    log.debug(f"Found {server=}")

    index = args.index
    log.debug(f"Found {index=}")

    host = args.host
    log.debug(f"Found {host=}")

    sourcetype = args.sourcetype
    log.debug(f"Found {sourcetype=}")

    delay = args.delay
    log.debug(f"Found {delay=}")

    max_queue_size = args.max_queue_size
    log.debug(f"Found {max_queue_size=}")

    batch_size = args.batch_size
    log.debug(f"Found {batch_size=}")

    patterns = args.patterns
    log.debug(f"Found {patterns=}")

    if isinstance(patterns, str):
        patterns = [patterns]

    no_verify = args.no_verify
    log.debug(f"Found {no_verify=}")

    # Resolve TLS verification once; reused for the Delve POST and the token fetch.
    if no_verify:
        verify = False
    elif args.ca_file:
        verify = str(args.ca_file)
    else:
        verify = True
    log.debug(f"Found {verify=}")

    # BUILD AUTH (basic or bearer client-credentials)
    if args.auth == "bearer":
        client_secret = args.client_secret
        if not client_secret and args.client_secret_file:
            client_secret = args.client_secret_file.read_text().strip()
        if not client_secret:
            client_secret = os.environ.get("DELVE_INGEST_CLIENT_SECRET")
        missing = [
            name for name, value in (
                ("--token-url", args.token_url),
                ("--client-id", args.client_id),
                ("--client-secret/--client-secret-file/DELVE_INGEST_CLIENT_SECRET", client_secret),
            ) if not value
        ]
        if missing:
            raise ValueError(
                f"--auth bearer requires: {', '.join(missing)}",
            )
        auth_spec = {
            "kind": "bearer",
            "token_url": args.token_url,
            "client_id": args.client_id,
            "client_secret": client_secret,
            "verify": verify,
        }
        log.debug("Using bearer client-credentials authentication")
    else:
        username = args.username
        log.debug(f"Found username: {username}")
        password = args.password   # DO NOT LOG PASSWORD
        if not username:
            if not sys.stdin.isatty():
                raise ValueError(
                    f"For non-interactive use, you must supply "
                    f"username and password on the command line",
                )
            username = input("Please specify username: ")
        if not password:
            if not sys.stdin.isatty():
                raise ValueError(
                    f"For non-interactive use, you must supply "
                    f"username and password on the command line",
                )
            password = getpass.getpass("Please specify password: ")
        auth_spec = {
            "kind": "basic",
            "username": username,
            "password": password,
        }
        log.debug("Using basic authentication")

    # BUILD COMPUTED VALUES
    starttime = time()
    log.info(f"start: {starttime}")

    url = f"{server}/api/events/"
    log.debug(f"Found url: {url}")

    if no_verify:
        log.warning(f"Hostname verification has been disabled")

    # INITIALIZE FILE POSITION DATA
    data_file = DATA_DIRECTORY.joinpath("tail-files.json")
    dead_letter_file = data_file.with_name("tail-files.deadletter.jsonl")
    log.debug(f"Found {data_file=}")
    file_positions = load_checkpoint(data_file, log)

    filenames = []
    for pattern in patterns:
        for filename in glob.iglob(pattern):
            filename = Path(filename).absolute()
            filenames.append(filename)
            # hash None: the file fingerprint is taken once it has 256 bytes.
            file_positions.setdefault(str(filename), {"current_position": 0, "hash": None, "window": None})
    save_checkpoint_best_effort(data_file, file_positions, log)

    # The durable checkpoint (file_positions, saved to data_file) only moves
    # when the sender reports a delivered batch. read_positions is how far this
    # process has read, so it can keep reading while a batch is being retried.
    read_positions = {
        str(filename): file_positions[str(filename)]["current_position"]
        for filename in filenames
    }
    read_windows = {str(filename): file_positions[str(filename)]["window"] for filename in filenames}
    generations = {str(filename): 0 for filename in filenames}

    event_queue = multiprocessing.Queue(maxsize=max_queue_size)
    logging_queue = multiprocessing.Queue(maxsize=max_queue_size)
    ack_queue = multiprocessing.Queue(maxsize=ACK_QUEUE_SIZE)
    stop_event = multiprocessing.Event()  # tells the sender to drain and exit
    stopping = StopFlag()  # tells this process to stop reading. Safe to set in a signal handler.
    _request_stop = make_stop_handler(stopping)

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), _request_stop)

    sender_process = multiprocessing.Process(
        target=sender_process_main,
        args=(
            event_queue,
            logging_queue,
            ack_queue,
            url,
            verify,
            auth_spec,
            batch_size,
            dead_letter_file,
            stop_event,
        ),
        daemon=True,
    )
    sender_process.start()

    carried_acks = {}  # acknowledgements that could not be saved yet

    def pump():
        """Print the sender's log lines and move checkpoints for delivered batches."""
        drain_log_queue(logging_queue, log)
        apply_acks(ack_queue, file_positions, generations, data_file, carried_acks, log.warning)

    def should_stop():
        # A sender that died on its own would leave the queue full for good.
        if not stopping.is_set() and not sender_process.is_alive():
            log.error("The sender process exited unexpectedly. Stopping. Undelivered events are sent on the next start.")
            stopping.set()
        return stopping.is_set()

    def put_event(entry):
        return put_with_stop(event_queue, entry, should_stop, pump)

    stopping.wait(1)
    pump()

    # MAIN PROGRAM LOOP
    while not should_stop():
        found_data = False
        pump()
        for filename in filenames:
            if should_stop():
                break
            key = str(filename)
            log.debug(f"Reading {filename=}")
            try:
                size = filename.stat().st_size
            except OSError:
                log.exception(f"{filename=} not found, could be rolling. Will circle back to it.")
                continue
            fp = fingerprint(filename)
            if fp is None:
                log.debug(f"Waiting for {filename=} to reach at least {FINGERPRINT_BYTES} bytes")
                continue
            current_position = check_rotation(
                key, filename, size, fp, file_positions, read_positions, read_windows, generations, data_file, log
            )
            if current_position == size:
                log.debug(f"No new data for {filename=}")
                continue
            log.debug(f"Found {current_position=}")
            try:
                with filename.open("rb") as fin:
                    fin.seek(current_position)
                    for line, end, window in read_complete_lines(fin, MAX_RECORD_BYTES, log.warning):
                        item = {
                            "index": index,
                            "host": host,
                            "source": key,
                            "sourcetype": sourcetype,
                            "text": line,
                        }
                        if not put_event((item, key, generations[key], end, window)):
                            break
                        current_position = end
                        read_windows[key] = window
                        found_data = True
            except OSError:
                log.exception(f"Could not read {filename=}, will try again")
                continue
            read_positions[key] = current_position

        if not found_data:
            log.debug(f"No new data in any monitored file, sleeping for {delay=}")
            stopping.wait(delay)

    # SHUTDOWN: give the sender a bounded time to deliver what is queued, then stop it.
    log.info(f"Stopping. Waiting up to {DRAIN_TIMEOUT} seconds for queued events to be delivered")
    stop_event.set()
    deadline = monotonic() + DRAIN_TIMEOUT + 5
    while sender_process.is_alive() and monotonic() < deadline:
        pump()
        sender_process.join(0.5)
    if sender_process.is_alive():
        log.warning("Sender did not finish in time, stopping it. Undelivered events are sent on the next start.")
        sender_process.terminate()
        sender_process.join(2)
        if sender_process.is_alive():
            sender_process.kill()  # the sender ignores SIGTERM on purpose
            sender_process.join(5)
    pump()
    for q in (event_queue, logging_queue, ack_queue):
        q.cancel_join_thread()
    log.info("Stopped")
    return 0

def build_auth(auth_spec):
    """Build a requests auth object from a plain, picklable spec.

    Called inside the sender process so any lock-bearing state (eg.
    ClientCredentialsAuth's refresh lock) is created fresh there, instead of
    being pickled across the multiprocessing start-method boundary.
    """
    if auth_spec["kind"] == "bearer":
        return ClientCredentialsAuth(
            token_url=auth_spec["token_url"],
            client_id=auth_spec["client_id"],
            client_secret=auth_spec["client_secret"],
            verify=auth_spec["verify"],
        )
    return requests.auth.HTTPBasicAuth(auth_spec["username"], auth_spec["password"])


RETRY_BASE_DELAY = 1  # seconds
RETRY_MAX_DELAY = 60  # seconds, cap for the backoff when the server gives no Retry-After
RETRY_AFTER_CAP = 3600  # seconds, longest Retry-After we honour
REQUEST_TIMEOUT = 60  # seconds
DRAIN_TIMEOUT = 30  # seconds to deliver queued events when stopping
AUTH_WARNING_INTERVAL = 300  # seconds between "credentials block delivery" warnings
ACK_QUEUE_SIZE = 1000  # delivery reports kept at most. A dropped one only delays the checkpoint.
MAX_RECORD_BYTES = 1_000_000  # longer lines are cut to this length
FINGERPRINT_BYTES = 256

DELIVERED = "delivered"
DEAD_LETTERED = "dead-lettered"
STOPPED = "stopped"

# 4xx answers that mean "try again later". 401 and 403 are included because a
# wrong or expired credential is fixed by the operator, and the events must
# wait for that instead of being parked in the dead-letter file.
RETRYABLE_CLIENT_ERRORS = {401, 403, 408, 429}


class StopFlag:
    """A stop request that is safe to set from a signal handler.

    Setting it only stores a value. It takes no lock, writes no log line and
    calls no Event method, so it cannot stall a thread that is in the middle of
    a ``threading.Event`` call. ``wait`` checks the flag in short steps.
    """

    def __init__(self):
        self._stop = False

    def set(self):
        self._stop = True

    def is_set(self):
        return self._stop

    def wait(self, timeout=None):
        end = None if timeout is None else monotonic() + timeout
        while not self._stop:
            step = 0.1
            if end is not None:
                remaining = end - monotonic()
                if remaining <= 0:
                    break
                step = min(step, remaining)
            sleep(step)
        return self._stop


def make_stop_handler(flag):
    def _request_stop(signum, frame):
        flag.set()
    return _request_stop


def check_rotation(key, filename, size, fp, file_positions, read_positions, read_windows, generations, data_file, log):
    """Adopt a first fingerprint, or reset a file that was rolled or replaced.

    Returns the position to read from. A reset moves the generation on, so
    acknowledgements for the old content are ignored from then on.
    """
    entry = file_positions[key]
    current_position = read_positions[key]
    if entry["hash"] is None:
        entry["hash"] = fp
        save_checkpoint_best_effort(data_file, file_positions, log)
    elif is_rotated(entry, fp, current_position, size, filename, read_windows.get(key)):
        log.info(f"{filename=} was rolled or replaced, reading it from the start")
        current_position = 0
        read_positions[key] = 0
        read_windows[key] = None
        generations[key] += 1
        file_positions[key] = {"current_position": 0, "hash": fp, "window": None}
        save_checkpoint_best_effort(data_file, file_positions, log)
    return current_position


def _log(logging_queue, level, message):
    """Put a log line for the main process. Never blocks: a full queue drops the line.

    Returns True if the line was queued.
    """
    try:
        logging_queue.put_nowait((level, message))
    except queue.Full:
        return False
    return True


def drain_log_queue(logging_queue, log):
    while True:
        try:
            level, message = logging_queue.get_nowait()
        except queue.Empty:
            return
        log.log(level, message)


def put_with_stop(event_queue, entry, should_stop, on_full, timeout=1):
    """Put ``entry`` on the queue without waiting for good.

    A full queue is retried every ``timeout`` seconds. ``on_full`` runs each
    time (the caller drains logs and acks there), and ``should_stop()`` is
    checked each time, so a stop request or a dead sender ends the wait.
    Returns False if it stopped without queueing the entry.
    """
    while not should_stop():
        try:
            event_queue.put(entry, timeout=timeout)
            return True
        except queue.Full:
            on_full()
    return False


def warn_blocked(logging_queue, status, state, interval=AUTH_WARNING_INTERVAL, clock=monotonic):
    """Try to warn, at most once per ``interval`` seconds, that credentials or permission block delivery.

    The line goes through the log queue, which drops lines when it is full. A
    dropped warning is tried again on the next 401 or 403.
    """
    now = clock()
    last = state.get("last")
    if last is not None and now - last < interval:
        return
    queued = _log(
        logging_queue, logging.WARNING,
        f"Delve answered {status}: the credentials or permissions used by this shipper "
        f"block delivery. Events are kept and retried. Check the username, password or token.",
    )
    if queued:
        state["last"] = now


_auth_warning_state = {}


def parse_retry_after(value, now=None):
    """Seconds from a Retry-After header (a number of seconds or an HTTP date), or None."""
    if value is None:
        return None
    value = str(value).strip()
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        now = now or datetime.now(timezone.utc)
        return max(0.0, (when - now).total_seconds())
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds


def retry_delay(response, attempt):
    """Seconds to wait before the next try.

    Uses the Retry-After header when the server sent one (capped), otherwise
    doubles from RETRY_BASE_DELAY up to RETRY_MAX_DELAY. The exponent is
    capped first so a long outage cannot make the number huge.
    """
    if response is not None:
        wait = parse_retry_after(response.headers.get("Retry-After"))
        if wait is not None:
            return min(wait, RETRY_AFTER_CAP)
    return min(RETRY_MAX_DELAY, RETRY_BASE_DELAY * 2 ** min(attempt, 16))


def is_permanent_error(status_code):
    """A 4xx answer that sending the same batch again will not fix."""
    return 400 <= status_code < 500 and status_code not in RETRYABLE_CLIENT_ERRORS


def write_dead_letter(path, events, status_code):
    """Append the events of a rejected batch to the dead-letter file. True if saved.

    True means the lines are written and flushed to disk and, where the platform
    can do it, the folder entry is flushed too. After a failure the same batch
    is tried again, so the file can hold the same events twice.
    """
    try:
        with open(path, "a", encoding="utf-8") as fout:
            stamp = datetime.now(timezone.utc).isoformat()
            for event in events:
                fout.write(json.dumps({"time": stamp, "status": status_code, "event": event}) + "\n")
            fout.flush()
            os.fsync(fout.fileno())
        # Every time, not only when the file is new: a retry after a failed
        # sync must not report success for a directory entry that is not on disk.
        sync_directory(os.path.dirname(os.path.abspath(path)))
    except OSError:
        return False
    return True


def deliver_batch(session, url, events, logging_queue, sleep_fn=sleep, give_up=None, dead_letter_file=None):
    """Post ``events`` until the server accepts them.

    Returns DELIVERED for a 2xx answer, DEAD_LETTERED when the server refused the
    batch for good (a 4xx that is not in RETRYABLE_CLIENT_ERRORS) and it was saved
    to ``dead_letter_file``, or STOPPED when ``give_up(delay)`` says to stop trying
    (``sleep_fn`` may also return False to say so). The wait the server asked for
    is never cut short: a retry is either made after the full wait or not at all.
    A 429, a 5xx, a network error or a redirect keeps the batch and tries again
    after a delay. Redirects are not followed, so credentials are never sent to
    another host.
    """
    attempt = 0
    while True:
        response = None
        try:
            response = session.post(
                url, json=events, timeout=REQUEST_TIMEOUT, allow_redirects=False
            )
        except Exception as e:
            _log(logging_queue, logging.ERROR, f"Request to delve failed: {e!r}")
        else:
            status = response.status_code
            if 200 <= status < 300:
                _log(logging_queue, logging.INFO, f"Received {response=} from delve")
                return DELIVERED
            if is_permanent_error(status) and dead_letter_file is not None:
                if write_dead_letter(dead_letter_file, events, status):
                    _log(
                        logging_queue, logging.ERROR,
                        f"Delve refused {len(events)} events with {status}. "
                        f"Saved them to {dead_letter_file} and moved on.",
                    )
                    return DEAD_LETTERED
                _log(logging_queue, logging.ERROR, f"Could not write {dead_letter_file}, will retry")
            elif status in (401, 403):
                warn_blocked(logging_queue, status, _auth_warning_state)
            elif 300 <= status < 400:
                _log(
                    logging_queue, logging.ERROR,
                    f"Delve answered {status} (redirect to {response.headers.get('Location')}). "
                    f"Redirects are not followed. Check the --server value.",
                )
            else:
                _log(
                    logging_queue, logging.WARNING,
                    f"Delve returned {status}, keeping {len(events)} events to retry",
                )
        delay = retry_delay(response, attempt)
        # give_up(delay) is True when stopping and the wait does not fit in the drain time.
        if give_up is not None and give_up(delay):
            _log(
                logging_queue, logging.WARNING,
                f"Stopping with {len(events)} events unsent: the next try is due in {delay} seconds, "
                f"after the drain time. They stay unsent now and are sent on the next start.",
            )
            return STOPPED
        _log(logging_queue, logging.INFO, f"Retrying in {delay} seconds")
        if sleep_fn(delay) is False:  # the sender stopped waiting for the drain time
            _log(
                logging_queue, logging.WARNING,
                f"Stopping with {len(events)} events unsent. They are sent on the next start.",
            )
            return STOPPED
        attempt += 1


def send_batch(session, url, batch, ack_queue, logging_queue, sleep_fn=sleep, give_up=None, dead_letter_file=None):
    """Deliver a batch of (event, filename, generation, end_position, window), then report it.

    The ack is only put on ``ack_queue`` once the batch is delivered or saved to
    the dead-letter file. It is what lets the main process move the saved file
    position. Returns the outcome of ``deliver_batch``.
    """
    outcome = deliver_batch(
        session, url, [entry[0] for entry in batch], logging_queue, sleep_fn, give_up, dead_letter_file
    )
    if outcome == STOPPED:
        return outcome
    # The window is a hash of the bytes before ``end``, taken from the file as it
    # was read. It ties the ack to that content, not to whatever the path holds later.
    ends = {}
    for _, filename, generation, end, window in batch:
        key = (filename, generation)
        if key not in ends or end > ends[key][0]:
            ends[key] = (end, window)
    for (filename, generation), (end, window) in ends.items():
        try:
            ack_queue.put_nowait((filename, generation, end, window))
        except queue.Full:
            # Later acks for the same file cover this one. At worst some events are sent twice after a restart.
            _log(logging_queue, logging.WARNING, "Ack queue is full, delaying the checkpoint")
    return outcome


def fingerprint(path):
    """Hash of the first 256 bytes of a file, or None while it is shorter than that."""
    try:
        with open(path, "rb") as fin:
            head = fin.read(FINGERPRINT_BYTES)
    except OSError:
        return None
    if len(head) < FINGERPRINT_BYTES:
        return None
    return hashlib.sha256(head).hexdigest()


def window_fingerprint(path, position):
    """Hash of the (up to 256) bytes just before ``position``, or None if the file is shorter.

    The head hash alone cannot tell a file from a replacement that starts with the
    same bytes. The bytes at the saved offset can.
    """
    if position <= 0:
        return None
    start = max(0, position - FINGERPRINT_BYTES)
    try:
        with open(path, "rb") as fin:
            fin.seek(start)
            window = fin.read(position - start)
    except OSError:
        return None
    if len(window) != position - start:
        return None
    return hashlib.sha256(window).hexdigest()


def is_rotated(entry, current_fingerprint, read_position, size, path, read_window=None):
    """True if the file at this path is not the one the saved position belongs to.

    It is when the head of the file changed, the file is shorter than where we
    have read, or the bytes just before the saved (acknowledged) offset, or just
    before the offset we have read to, changed.
    """
    if entry["hash"] != current_fingerprint or read_position > size:
        return True
    if read_position > 0 and read_window is not None and window_fingerprint(path, read_position) != read_window:
        return True
    saved = entry["current_position"]
    if saved > 0 and window_fingerprint(path, saved) != entry.get("window"):
        return True
    return False


def sync_directory(directory):
    """Flush a directory entry to disk after a create or replace.

    Returns True when flushed, and False where the platform cannot do it
    (Windows cannot open a directory like this, so there the shipper relies on
    the file system). Raises OSError if the platform can and it failed.
    """
    if os.name == "nt":
        return False
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return True


def _write_file_atomically(data_file, content):
    """Write ``content`` to a temp file, flush its data to disk, then replace ``data_file``."""
    tmp = data_file.with_name(data_file.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fout:
        fout.write(content)
        fout.flush()
        os.fsync(fout.fileno())
    os.replace(tmp, data_file)


def save_checkpoint(data_file, positions):
    """Write the checkpoint so a crash leaves either the old or the new file, never half of one.

    The new data is flushed to disk before the replace, and the folder is flushed
    after it. If the folder flush fails, the old checkpoint is put back (best
    effort), so a restart does not load an offset the shipper did not keep, and
    OSError is raised so the caller keeps the old position.
    """
    try:
        previous = data_file.read_text(encoding="utf-8")
    except OSError:
        previous = None
    _write_file_atomically(data_file, json.dumps(positions))
    directory = os.path.dirname(os.path.abspath(data_file))
    try:
        sync_directory(directory)
    except OSError:
        try:
            if previous is None:
                data_file.unlink()
            else:
                _write_file_atomically(data_file, previous)
            sync_directory(directory)
        except OSError:
            pass  # the original error below is the one to report
        raise


def save_checkpoint_best_effort(data_file, positions, log):
    """Save the checkpoint for a change that does not move an offset forward (a failure is only logged)."""
    try:
        save_checkpoint(data_file, positions)
    except OSError as e:
        log.warning(f"Could not save the checkpoint {data_file}: {e}")


def load_checkpoint(data_file, log):
    """Read the checkpoint. A missing, torn or corrupt file does not stop the shipper.

    A file that cannot be read is kept as ``<name>.corrupt`` and the shipper
    starts every file from the beginning (events may be sent twice, none are
    skipped). Entries that are not valid, or that have an offset but no
    fingerprint, are reset the same way.
    """
    try:
        data_file.with_name(data_file.name + ".tmp").unlink()  # leftover of an interrupted save
    except OSError:
        pass
    if not data_file.exists():
        return {}
    try:
        raw = json.loads(data_file.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("checkpoint is not an object")
    except (OSError, ValueError) as e:
        log.error(f"Checkpoint {data_file} is unreadable ({e}). Keeping it as .corrupt and reading all files from the start.")
        try:
            os.replace(data_file, data_file.with_name(data_file.name + ".corrupt"))
        except OSError:
            pass
        return {}
    positions = {}
    for key, entry in raw.items():
        position = entry.get("current_position") if isinstance(entry, dict) else None
        saved_hash = entry.get("hash") if isinstance(entry, dict) else None
        window = entry.get("window") if isinstance(entry, dict) else None
        if not (
            isinstance(position, int) and not isinstance(position, bool) and position >= 0
            and (saved_hash is None or isinstance(saved_hash, str))
            and (window is None or isinstance(window, str))
        ):
            log.warning(f"Checkpoint entry for {key} is invalid, reading that file from the start")
        elif position > 0 and (saved_hash is None or window is None):
            # An offset with no fingerprint cannot be trusted: the file may have been replaced.
            log.warning(
                f"Checkpoint entry for {key} has an offset but no fingerprint, "
                f"reading that file from the start (events may be sent twice)"
            )
        else:
            positions[key] = {"current_position": position, "hash": saved_hash, "window": window}
    return positions


def _window_before(fin):
    """Hash of the (up to 256) bytes before the current position of an open binary file.

    Read from the same open file, so it describes the file that was read even if
    the path is replaced a moment later. The position is restored.
    """
    end = fin.tell()
    start = max(0, end - FINGERPRINT_BYTES)
    fin.seek(start)
    data = fin.read(end - start)
    fin.seek(end)
    return hashlib.sha256(data).hexdigest() if len(data) == end - start else None


def _text(raw):
    return raw.decode("utf-8", errors="replace").replace("\r\n", "\n")


def read_complete_lines(fin, max_bytes=MAX_RECORD_BYTES, warn=None):
    """Yield (line, end_offset, window) for each complete line from the current position.

    ``fin`` is a file opened in binary mode. Lines are decoded as UTF-8. A line
    at the end of the file without its newline yet is left for the next pass, and
    the reader does not wait for it. A line longer than ``max_bytes`` is cut to
    that length and the rest of it is skipped. ``window`` ties the end offset to
    the content that was read (see ``_window_before``).
    """
    while True:
        start = fin.tell()
        line = fin.readline(max_bytes + 1)
        if not line:
            return
        if line.endswith(b"\n"):
            yield _text(line), fin.tell(), _window_before(fin)
            continue
        if len(line) > max_bytes:
            while True:
                chunk = fin.readline(65536)
                if not chunk or chunk.endswith(b"\n"):
                    break
            if not chunk:
                fin.seek(start)  # the end of the line is not written yet
                return
            if warn:
                warn(f"Line over {max_bytes} bytes was cut")
            yield _text(line[:max_bytes]) + "\n", fin.tell(), _window_before(fin)
            continue
        fin.seek(start)  # a partial line, wait for the rest
        return


def apply_acks(ack_queue, file_positions, generations, data_file, carry=None, warn=None):
    """Move saved file positions forward for delivered batches and write them.

    An ack counts only if it belongs to the file's current generation. It carries
    the window of the content that was read, so it never looks at the file again
    and a late ack from a replaced file cannot describe the replacement. The
    position moves in memory only if the checkpoint was saved (file and, where the
    platform can, folder). If saving fails the acks wait in ``carry`` for the next call.
    """
    carry = {} if carry is None else carry
    while True:
        try:
            filename, generation, end, window = ack_queue.get_nowait()
        except queue.Empty:
            break
        if filename not in carry or end > carry[filename][1]:
            carry[filename] = (generation, end, window)
    updates = {}
    for filename, (generation, end, window) in list(carry.items()):
        entry = file_positions.get(filename)
        if entry is None or generations.get(filename) != generation or window is None:
            del carry[filename]  # the file was rolled since this batch was read
        elif end > entry["current_position"]:
            updates[filename] = (end, window)
        else:
            del carry[filename]
    if not updates:
        return False
    old = {f: (file_positions[f]["current_position"], file_positions[f]["window"]) for f in updates}
    for filename, (end, window) in updates.items():
        file_positions[filename]["current_position"] = end
        file_positions[filename]["window"] = window
    try:
        save_checkpoint(data_file, file_positions)
    except OSError as e:
        for filename, (position, window) in old.items():
            file_positions[filename]["current_position"] = position
            file_positions[filename]["window"] = window
        if warn:
            warn(f"Could not save the checkpoint, keeping the old position and trying again: {e}")
        return False
    for filename in updates:
        carry.pop(filename, None)
    return True


def sender_process_main(*args, **kwargs):
    """Entry point of the sender process.

    Ctrl+C, Ctrl+Break and SIGTERM can reach every process in the group. The
    sender ignores them and stops only when the main process sets
    ``stop_event``, after it has had the chance to deliver what is queued,
    or when the main process is gone.
    """
    # With fork, this process starts with the parent's handlers. Replace them,
    # so a SIGTERM sent to the whole group cannot end the drain early. The
    # parent stops the sender with stop_event, and kills it as a last resort.
    for name in ("SIGINT", "SIGBREAK", "SIGTERM"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.SIG_IGN)
    send_to_delve(*args, **kwargs)


def parent_gone():
    parent = multiprocessing.parent_process()
    return parent is not None and not parent.is_alive()


def send_to_delve(event_queue, logging_queue, ack_queue, url, verify, auth_spec, batch_size,
                  dead_letter_file, stop_event, drain_timeout=DRAIN_TIMEOUT, session=None):
    timeout = 1 # seconds
    if session is None:
        session = requests.Session()
        session.verify = verify
        session.auth = build_auth(auth_spec)
    state = {"deadline": None}

    def give_up(extra=0):
        # Once told to stop, keep trying for drain_timeout seconds, then give up.
        # With extra > 0: True if a wait of that many seconds would pass the deadline.
        if parent_gone():
            return True
        if not stop_event.is_set():
            return False
        if state["deadline"] is None:
            state["deadline"] = monotonic() + drain_timeout
        return monotonic() + extra >= state["deadline"]

    def wait(delay):
        """Wait the full time the server asked for. Return False to give up instead."""
        end = monotonic() + delay
        while True:
            remaining = end - monotonic()
            if remaining <= 0:
                return True
            if stop_event.is_set():
                if give_up(remaining):
                    return False
                sleep(min(remaining, 0.5))
            else:
                stop_event.wait(min(remaining, 0.5))
                if parent_gone():
                    return False

    current_batch = []
    _log(logging_queue, logging.DEBUG, "Sender process entering main loop.")
    while True:
        try:
            current_batch.append(event_queue.get(timeout=timeout))
        except queue.Empty:
            if (stop_event.is_set() or parent_gone()) and not current_batch:
                return
        else:
            if len(current_batch) < batch_size:
                continue
        if current_batch:
            _log(logging_queue, logging.INFO, "Sending request to delve")
            outcome = send_batch(
                session, url, current_batch, ack_queue, logging_queue,
                sleep_fn=wait, give_up=give_up, dead_letter_file=dead_letter_file,
            )
            if outcome == STOPPED:
                return
            current_batch.clear()
        if give_up():
            return


if __name__ == "__main__":
    log = logging.getLogger(__name__)
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except:
        log.exception(f"An unhandled exception has occurred")
