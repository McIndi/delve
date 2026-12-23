# Copyright (c) 2025-2026 McIndi Solutions, LLC
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

"""A CLI program to tail a file and create events in delve
through the delve REST API.
"""
import os
import sys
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
import multiprocessing
from time import (
    time,
    sleep,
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
    log.debug(f"Found {data_file=}")
    if data_file.exists():
        log.debug(f"{data_file=} exists")
        file_positions = json.loads(data_file.read_text())
    else:
        log.debug(f"{data_file=} does not exist")
        file_positions = {}
        data_file.write_text(json.dumps(file_positions))

    filenames = []
    for pattern in patterns:
        for filename in glob.iglob(pattern):
            filename = Path(filename)
            filenames.append(filename.absolute())
            if str(filename) not in file_positions:
                while filename.stat().st_size < 256:
                    sleep(0.1)
                file_positions[str(filename.absolute())] = {
                    "current_position": 0,
                    "hash": hashlib.sha256(filename.open('rb').read(256)).hexdigest(),
                }
                data_file.write_text(json.dumps(file_positions))

    # The durable checkpoint (file_positions, saved to data_file) only moves
    # when the sender reports a delivered batch. read_positions is how far this
    # process has read, so it can keep reading while a batch is being retried.
    read_positions = {
        str(filename): file_positions[str(filename)]["current_position"]
        for filename in filenames
    }
    generations = {str(filename): 0 for filename in filenames}

    event_queue = multiprocessing.Queue(maxsize=max_queue_size)
    logging_queue = multiprocessing.Queue(maxsize=max_queue_size)
    ack_queue = multiprocessing.Queue()
    sender_process = multiprocessing.Process(
        target=send_to_delve,
        args=(
            event_queue,
            logging_queue,
            ack_queue,
            url,
            verify,
            auth_spec,
            batch_size,
        ),
        daemon=True,
    )
    sender_process.start()
    def _terminate_sender():
        sender_process.terminate()
        sleep(5)
        sender_process.close()
    atexit.register(_terminate_sender)

    sleep(1)
    while not logging_queue.empty():
        level, message = logging_queue.get()
        log.debug(f"Found {level=}, {message=}")
        log.log(level=level, msg=message)

    # MAIN PROGRAM LOOP
    while True:
        found_data = False
        apply_acks(ack_queue, file_positions, generations, data_file)
        for filename in filenames:
            while not logging_queue.empty():
                level, message = logging_queue.get()
                log.debug(f"Found {level=}, {message=}")
                log.log(level=level, msg=message)

            log.debug(f"Reading {filename=}")
            current_position = read_positions[str(filename)]
            log.debug(f"Found {current_position=}")
            try:
                size = filename.stat().st_size
            except:
                log.exception(f"{filename=} not found, could be rolling. Will circle back to it.")
                sleep(0.1)
                continue
            if current_position == size:
                # No new data
                log.debug(f"No new data for {filename=}")
                continue
            found_data = True
            if current_position > size:
                log.info(f"Found {current_position=}")
                while filename.stat().st_size < 256:
                    log.info(f"Waiting for {filename=} to reach at least 256 bytes")
                    sleep(0.1)
                current_position = 0
                read_positions[str(filename)] = 0
                # Batches already queued for the old content must not move the checkpoint.
                generations[str(filename)] += 1
                file_positions[str(filename)] = {
                    "current_position": 0,
                    "hash": hashlib.sha256(filename.open('rb').read(256)).hexdigest(),
                }
                log.debug(f"Writing file positions {data_file=}")
                data_file.write_text(json.dumps(file_positions))
            with filename.open("r") as fin:
                log.debug(f"Opened {filename=} for reading, seeking to {current_position=}")
                fin.seek(current_position)
                while True:
                    line = fin.readline()
                    if not line:
                        break
                    while not ("\n" in line) and not ("\r" in line):
                        # Don't have a whole line yet
                        sleep(0.1)
                        line += fin.readline()
                    log.info(f"Found {line=}")
                    item = {
                        "index": index,
                        "host": host,
                        "source": str(filename),
                        "sourcetype": sourcetype,
                        "text": line,
                    }
                    current_position = fin.tell()
                    event_queue.put((item, str(filename), generations[str(filename)], current_position))
                    log.debug(f"Now {current_position=}")
            
            read_positions[str(filename)] = current_position
            log.debug(f"Checking {logging_queue=} for log messages")
            while not logging_queue.empty():
                level, message = logging_queue.get()
                log.debug(f"Found {level=}, {message=}")
                log.log(level=level, msg=message)

        if not found_data:
            log.debug(f"No new data in any monitored file, sleeping for {delay=}")
            sleep(delay)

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


def retry_delay(response, attempt):
    """Seconds to wait before the next try.

    Uses the Retry-After header (seconds) when the server sent one, otherwise
    doubles from RETRY_BASE_DELAY up to RETRY_MAX_DELAY.
    """
    if response is not None:
        try:
            wait = float(response.headers.get("Retry-After"))
        except (TypeError, ValueError):
            wait = None
        if wait is not None and wait >= 0:
            return min(wait, RETRY_AFTER_CAP)
    return min(RETRY_MAX_DELAY, RETRY_BASE_DELAY * 2 ** attempt)


def deliver_batch(session, url, events, logging_queue, sleep_fn=sleep):
    """Post ``events`` until the server accepts them (2xx).

    A 429, any other error status, or a network error keeps the batch and
    tries again after a delay. Nothing is dropped. A batch the server will
    never accept (for example a 400) is retried forever and logged each time,
    so the problem is visible instead of silently losing events.
    """
    attempt = 0
    while True:
        response = None
        try:
            response = session.post(url, json=events, timeout=REQUEST_TIMEOUT)
        except Exception as e:
            logging_queue.put((logging.ERROR, f"Request to delve failed: {e!r}"))
        else:
            if 200 <= response.status_code < 300:
                logging_queue.put((logging.INFO, f"Received {response=} from delve"))
                return
            logging_queue.put((
                logging.WARNING,
                f"Delve returned {response.status_code}, keeping {len(events)} events to retry",
            ))
        delay = retry_delay(response, attempt)
        logging_queue.put((logging.INFO, f"Retrying in {delay} seconds"))
        sleep_fn(delay)
        attempt += 1


def send_batch(session, url, batch, ack_queue, logging_queue, sleep_fn=sleep):
    """Deliver a batch of (event, filename, generation, end_position), then report it.

    The ack is only put on ``ack_queue`` once delivery worked, and it is what
    lets the main process move the saved file position.
    """
    deliver_batch(session, url, [entry[0] for entry in batch], logging_queue, sleep_fn)
    ends = {}
    for _, filename, generation, end in batch:
        key = (filename, generation)
        ends[key] = max(end, ends.get(key, 0))
    for (filename, generation), end in ends.items():
        ack_queue.put((filename, generation, end))


def apply_acks(ack_queue, file_positions, generations, data_file):
    """Move saved file positions forward for delivered batches and write them."""
    changed = False
    while True:
        try:
            filename, generation, end = ack_queue.get_nowait()
        except queue.Empty:
            break
        entry = file_positions.get(filename)
        if entry is None or generations.get(filename) != generation:
            continue  # the file was rolled since this batch was read
        if end > entry["current_position"]:
            entry["current_position"] = end
            changed = True
    if changed:
        data_file.write_text(json.dumps(file_positions))
    return changed


def send_to_delve(event_queue, logging_queue, ack_queue, url, verify, auth_spec, batch_size):
    timeout = 1 # seconds
    session = requests.Session()
    session.verify = verify
    session.auth = build_auth(auth_spec)
    current_batch = []
    logging_queue.put((logging.DEBUG, "Sender process entering main loop."))
    while True:
        try:
            current_batch.append(event_queue.get(timeout=timeout))
        except queue.Empty:
            logging_queue.put((logging.DEBUG, "Event queue is empty"))
        else:
            if len(current_batch) < batch_size:
                continue
        if current_batch:
            logging_queue.put((logging.INFO, "Sending request to delve"))
            send_batch(session, url, current_batch, ack_queue, logging_queue)
            current_batch.clear()


if __name__ == "__main__":
    log = logging.getLogger(__name__)
    try:
        sys.exit(main())
    except:
        log.exception(f"An unhandled exception has occurred")
