# Copyright (C) 2025 All rights reserved.
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

import importlib.util
import json
import queue
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests
from django.conf import settings

_path = Path(settings.BASE_DIR) / 'utilities' / 'cli' / 'tail-files.py'
_spec = importlib.util.spec_from_file_location('tail_files_under_test', _path)
tail_files = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tail_files)


class FakeResponse:
    def __init__(self, status_code, headers=None):
        self.status_code = status_code
        self.headers = headers or {}
        self.text = ''


class FakeSession:
    """Plays back a list of responses (or exceptions) and records each post."""

    def __init__(self, outcomes, ack_queue=None):
        self.outcomes = list(outcomes)
        self.posted = []
        self.ack_queue = ack_queue
        self.acks_seen_during_posts = []
        self.allow_redirects_seen = []

    def post(self, url, json=None, timeout=None, allow_redirects=True):
        self.allow_redirects_seen.append(allow_redirects)
        self.posted.append(list(json))
        if self.ack_queue is not None:
            self.acks_seen_during_posts.append(self.ack_queue.qsize())
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def entries(filename='/log/a.log', generation=0):
    return [
        ({'text': 'one\n'}, filename, generation, 4),
        ({'text': 'two\n'}, filename, generation, 8),
    ]


class DeliverBatchTests(unittest.TestCase):
    def setUp(self):
        self.sleeps = []
        self.logs = queue.Queue()

    def deliver(self, session):
        tail_files.deliver_batch(
            session, 'https://delve.invalid/api/events/', [{'text': 'x'}], self.logs,
            sleep_fn=self.sleeps.append,
        )

    def test_throttled_batch_is_kept_and_sent_again_after_retry_after(self):
        session = FakeSession([
            FakeResponse(429, {'Retry-After': '7'}),
            FakeResponse(429),
            FakeResponse(503),
            FakeResponse(201),
        ])
        self.deliver(session)
        self.assertEqual(session.posted, [[{'text': 'x'}]] * 4)
        # Retry-After first, then backoff 2s and 4s when the server gives none.
        self.assertEqual(self.sleeps, [7.0, 2, 4])

    def test_network_error_is_retried(self):
        session = FakeSession([requests.ConnectionError('down'), FakeResponse(200)])
        self.deliver(session)
        self.assertEqual(len(session.posted), 2)
        self.assertEqual(self.sleeps, [1])

    def test_backoff_is_capped(self):
        session = FakeSession([FakeResponse(500)] * 10 + [FakeResponse(200)])
        self.deliver(session)
        self.assertEqual(max(self.sleeps), tail_files.RETRY_MAX_DELAY)

    def test_very_long_retry_after_is_capped(self):
        session = FakeSession([FakeResponse(429, {'Retry-After': '999999'}), FakeResponse(200)])
        self.deliver(session)
        self.assertEqual(self.sleeps, [tail_files.RETRY_AFTER_CAP])


class CheckpointTests(unittest.TestCase):
    def test_ack_is_sent_only_after_delivery_works(self):
        acks = queue.Queue()
        session = FakeSession([FakeResponse(429, {'Retry-After': '1'}), FakeResponse(201)], acks)
        tail_files.send_batch(
            session, 'https://delve.invalid/', entries(), acks, queue.Queue(), sleep_fn=lambda s: None
        )
        # No ack existed during either post, so a crash mid-retry saves nothing.
        self.assertEqual(session.acks_seen_during_posts, [0, 0])
        self.assertEqual(acks.get_nowait(), ('/log/a.log', 0, 8))
        self.assertTrue(acks.empty())

    def test_checkpoint_does_not_move_without_an_ack(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_file = Path(tmp) / 'positions.json'
            positions = {'/log/a.log': {'current_position': 0, 'hash': 'h'}}
            changed = tail_files.apply_acks(queue.Queue(), positions, {'/log/a.log': 0}, data_file)
            self.assertFalse(changed)
            self.assertFalse(data_file.exists())

    def test_ack_moves_and_saves_the_checkpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_file = Path(tmp) / 'positions.json'
            positions = {'/log/a.log': {'current_position': 0, 'hash': 'h'}}
            acks = queue.Queue()
            acks.put(('/log/a.log', 0, 8))
            acks.put(('/log/a.log', 0, 4))  # older ack must not move it back
            tail_files.apply_acks(acks, positions, {'/log/a.log': 0}, data_file)
            self.assertEqual(positions['/log/a.log']['current_position'], 8)
            saved = json.loads(data_file.read_text())
            self.assertEqual(saved['/log/a.log']['current_position'], 8)

    def test_ack_for_a_rolled_file_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_file = Path(tmp) / 'positions.json'
            positions = {'/log/a.log': {'current_position': 0, 'hash': 'h'}}
            acks = queue.Queue()
            acks.put(('/log/a.log', 0, 8))
            tail_files.apply_acks(acks, positions, {'/log/a.log': 1}, data_file)
            self.assertEqual(positions['/log/a.log']['current_position'], 0)


class RetryAfterTests(unittest.TestCase):
    def test_seconds_and_http_date(self):
        from datetime import datetime, timezone
        now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(tail_files.parse_retry_after('5'), 5.0)
        self.assertEqual(
            tail_files.parse_retry_after('Thu, 01 Jan 2026 12:00:30 GMT', now=now), 30.0
        )
        self.assertEqual(tail_files.parse_retry_after('Thu, 01 Jan 2026 11:00:00 GMT', now=now), 0.0)

    def test_bad_values_are_ignored(self):
        for bad in [None, '', 'soon', '-3', 'nan', 'inf']:
            self.assertIsNone(tail_files.parse_retry_after(bad), bad)

    def test_http_date_header_sets_the_delay(self):
        from email.utils import format_datetime
        from datetime import datetime, timedelta, timezone
        when = datetime.now(timezone.utc) + timedelta(seconds=120)
        response = FakeResponse(429, {'Retry-After': format_datetime(when, usegmt=True)})
        self.assertTrue(100 <= tail_files.retry_delay(response, 0) <= 120)

    def test_huge_attempt_count_cannot_overflow(self):
        import threading
        result = []
        # Uncapped, 2 ** (10 ** 12) would run for hours, so run it with a time limit.
        thread = threading.Thread(
            target=lambda: result.append(tail_files.retry_delay(None, 10 ** 12)), daemon=True
        )
        thread.start()
        thread.join(5)
        self.assertEqual(result, [tail_files.RETRY_MAX_DELAY])
        self.assertEqual(tail_files.retry_delay(None, 0), tail_files.RETRY_BASE_DELAY)


class ErrorHandlingTests(unittest.TestCase):
    def setUp(self):
        self.logs = queue.Queue()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dead = Path(self.tmp.name) / 'dead.jsonl'

    def deliver(self, session, **kwargs):
        return tail_files.deliver_batch(
            session, 'https://delve.invalid/api/events/', [{'text': 'x'}], self.logs,
            sleep_fn=lambda s: None, dead_letter_file=self.dead, **kwargs
        )

    def test_permanent_error_goes_to_dead_letter_and_counts_as_done(self):
        session = FakeSession([FakeResponse(400)])
        self.assertEqual(self.deliver(session), tail_files.DEAD_LETTERED)
        lines = self.dead.read_text().splitlines()
        self.assertEqual(json.loads(lines[0])['event'], {'text': 'x'})
        self.assertEqual(json.loads(lines[0])['status'], 400)

    def test_dead_lettered_batch_is_acked_so_later_batches_go_on(self):
        acks = queue.Queue()
        session = FakeSession([FakeResponse(400), FakeResponse(201)])
        outcome = tail_files.send_batch(
            session, 'u', entries(), acks, queue.Queue(), sleep_fn=lambda s: None,
            dead_letter_file=self.dead,
        )
        self.assertEqual(outcome, tail_files.DEAD_LETTERED)
        self.assertEqual(acks.get_nowait(), ('/log/a.log', 0, 8))
        # The next batch is not held up.
        outcome = tail_files.send_batch(
            session, 'u', entries(), acks, queue.Queue(), sleep_fn=lambda s: None,
            dead_letter_file=self.dead,
        )
        self.assertEqual(outcome, tail_files.DELIVERED)

    def test_retryable_client_errors_are_not_dead_lettered(self):
        for status in (401, 403, 408, 429, 500, 503):
            self.assertFalse(tail_files.is_permanent_error(status), status)
        for status in (400, 404, 413, 422):
            self.assertTrue(tail_files.is_permanent_error(status), status)

    def test_redirect_is_not_followed_and_is_retried(self):
        session = FakeSession([FakeResponse(302, {'Location': 'https://elsewhere.invalid/'}), FakeResponse(201)])
        self.assertEqual(self.deliver(session), tail_files.DELIVERED)
        self.assertEqual(len(session.posted), 2)
        self.assertFalse(session.allow_redirects_seen[0])
        self.assertFalse(self.dead.exists())

    def test_persistent_failure_then_recovery(self):
        session = FakeSession([FakeResponse(503)] * 25 + [FakeResponse(201)])
        self.assertEqual(self.deliver(session), tail_files.DELIVERED)
        self.assertEqual(len(session.posted), 26)

    def test_give_up_stops_retrying_without_a_delivery(self):
        session = FakeSession([FakeResponse(503)] * 50)
        calls = []
        def give_up():
            calls.append(1)
            return len(calls) >= 3
        self.assertEqual(self.deliver(session, give_up=give_up), tail_files.STOPPED)
        self.assertEqual(len(session.posted), 3)

    def test_unwritable_dead_letter_file_means_keep_retrying(self):
        self.dead = Path(self.tmp.name)  # a directory, cannot be opened for append
        session = FakeSession([FakeResponse(400), FakeResponse(201)])
        self.assertEqual(self.deliver(session), tail_files.DELIVERED)


class LivenessTests(unittest.TestCase):
    def test_log_lines_never_block_the_sender(self):
        full = queue.Queue(maxsize=1)
        full.put('x')
        tail_files._log(full, 20, 'dropped, not blocked')  # must return at once

    def test_full_ack_queue_does_not_block_the_sender(self):
        acks = queue.Queue(maxsize=1)
        acks.put('old')
        session = FakeSession([FakeResponse(201)])
        outcome = tail_files.send_batch(session, 'u', entries(), acks, queue.Queue())
        self.assertEqual(outcome, tail_files.DELIVERED)

    def run_sender(self, session, items, stop_after, drain_timeout):
        import threading
        event_queue, logs, acks = queue.Queue(), queue.Queue(), queue.Queue()
        for item in items:
            event_queue.put(item)
        stop = threading.Event()
        thread = threading.Thread(
            target=tail_files.send_to_delve,
            args=(event_queue, logs, acks, 'u', True, None, 10, None, stop),
            kwargs={'drain_timeout': drain_timeout, 'session': session},
            daemon=True,
        )
        thread.start()
        stop_after(stop)
        thread.join(15)
        return thread, acks

    def test_sender_delivers_queued_events_then_exits_on_stop(self):
        session = FakeSession([FakeResponse(201)])
        thread, acks = self.run_sender(session, entries(), lambda stop: stop.set(), 5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(acks.get_nowait(), ('/log/a.log', 0, 8))

    def test_sender_gives_up_after_the_drain_time_when_the_server_is_down(self):
        session = FakeSession([FakeResponse(503)] * 10000)
        thread, acks = self.run_sender(session, entries(), lambda stop: stop.set(), 1)
        self.assertFalse(thread.is_alive())
        self.assertTrue(acks.empty())  # nothing was delivered, so the checkpoint stays put


class RecordReadingTests(unittest.TestCase):
    def read(self, text, max_chars=20):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'f.log'
            path.write_text(text, newline='')
            with path.open('r') as fin:
                return list(tail_files.read_complete_lines(fin, max_chars))

    def test_complete_lines_and_offsets(self):
        self.assertEqual(self.read('aa\nbb\n'), [('aa\n', 3), ('bb\n', 6)])

    def test_partial_last_line_is_left_for_later(self):
        self.assertEqual(self.read('aa\nbb'), [('aa\n', 3)])

    def test_oversize_line_is_cut_and_the_rest_skipped(self):
        got = self.read('x' * 50 + '\nok\n')
        self.assertEqual(got[0][0], 'x' * 20 + '\n')
        self.assertEqual(got[0][1], 51)
        self.assertEqual(got[1], ('ok\n', 54))

    def test_oversize_line_without_its_end_yet_is_not_consumed(self):
        self.assertEqual(self.read('x' * 50), [])


class CheckpointFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.data = self.dir / 'tail-files.json'
        self.log = mock.Mock()

    def test_save_then_load(self):
        positions = {'/a': {'current_position': 5, 'hash': 'h'}}
        tail_files.save_checkpoint(self.data, positions)
        self.assertEqual(tail_files.load_checkpoint(self.data, self.log), positions)
        self.assertEqual([p.name for p in self.dir.iterdir()], ['tail-files.json'])  # no temp file left

    def test_a_crash_while_saving_leaves_the_old_checkpoint(self):
        old = {'/a': {'current_position': 5, 'hash': 'h'}}
        tail_files.save_checkpoint(self.data, old)
        with mock.patch.object(tail_files.os, 'replace', side_effect=OSError('crash')):
            with self.assertRaises(OSError):
                tail_files.save_checkpoint(self.data, {'/a': {'current_position': 99, 'hash': 'h'}})
        self.assertEqual(tail_files.load_checkpoint(self.data, self.log), old)

    def test_torn_checkpoint_is_kept_aside_and_does_not_crash(self):
        self.data.write_text('{"/a": {"current_pos')
        self.assertEqual(tail_files.load_checkpoint(self.data, self.log), {})
        self.assertTrue((self.dir / 'tail-files.json.corrupt').exists())
        self.assertFalse(self.data.exists())
        self.assertTrue(self.log.error.called)

    def test_wrong_shape_and_bad_entries(self):
        self.data.write_text('[1, 2]')
        self.assertEqual(tail_files.load_checkpoint(self.data, self.log), {})
        self.data.write_text(json.dumps({
            '/ok': {'current_position': 3, 'hash': None},
            '/neg': {'current_position': -1, 'hash': 'h'},
            '/str': {'current_position': '4', 'hash': 'h'},
            '/none': 7,
        }))
        self.assertEqual(
            tail_files.load_checkpoint(self.data, self.log),
            {'/ok': {'current_position': 3, 'hash': None}},
        )

    def test_missing_file_and_leftover_temp_file(self):
        (self.dir / 'tail-files.json.tmp').write_text('half')
        self.assertEqual(tail_files.load_checkpoint(self.data, self.log), {})
        self.assertFalse((self.dir / 'tail-files.json.tmp').exists())


class RotationTests(unittest.TestCase):
    def test_fingerprint_needs_256_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'f.log'
            path.write_text('x' * 255)
            self.assertIsNone(tail_files.fingerprint(path))
            path.write_text('x' * 256)
            self.assertIsNotNone(tail_files.fingerprint(path))
            self.assertIsNone(tail_files.fingerprint(Path(tmp) / 'missing.log'))

    def test_replaced_file_is_found_even_when_it_is_bigger(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'f.log'
            path.write_text('a' * 300)
            saved = tail_files.fingerprint(path)
            path.write_text('b' * 900)  # a new file, larger than the saved position
            self.assertTrue(tail_files.is_rotated(saved, tail_files.fingerprint(path), 300, 900))

    def test_growing_file_is_not_rotated(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'f.log'
            path.write_text('a' * 300)
            saved = tail_files.fingerprint(path)
            path.write_text('a' * 300 + 'more lines\n')
            self.assertFalse(tail_files.is_rotated(saved, tail_files.fingerprint(path), 300, 311))

    def test_truncated_file_is_rotated(self):
        self.assertTrue(tail_files.is_rotated('h', 'h', 500, 100))


class CrashTests(unittest.TestCase):
    """Run the read, send and save steps by hand and stop between them."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.log_file = self.dir / 'app.log'
        self.log_file.write_text(''.join(f'line {n}\n' for n in range(1, 4)))
        self.data = self.dir / 'tail-files.json'
        self.key = str(self.log_file)

    def start(self):
        """Start the way main() does: load the checkpoint, read from it."""
        positions = tail_files.load_checkpoint(self.data, mock.Mock())
        positions.setdefault(self.key, {'current_position': 0, 'hash': None})
        with self.log_file.open('r') as fin:
            fin.seek(positions[self.key]['current_position'])
            batch = [({'text': line}, self.key, 0, end) for line, end in tail_files.read_complete_lines(fin)]
        return positions, batch

    def test_crash_after_the_server_stored_the_batch_sends_it_again_and_loses_nothing(self):
        stored = []
        class Server(FakeSession):
            def post(self, url, json=None, timeout=None, allow_redirects=True):
                stored.extend(e['text'] for e in json)
                return FakeResponse(201)
        acks = queue.Queue()
        positions, batch = self.start()
        tail_files.send_batch(Server([]), 'u', batch, acks, queue.Queue())
        # Crash here: the batch is stored but apply_acks never ran.
        self.assertFalse(self.data.exists() and 'line 3' in self.data.read_text())

        positions, batch = self.start()  # restart
        tail_files.send_batch(Server([]), 'u', batch, acks, queue.Queue())
        self.assertEqual(stored, ['line 1\n', 'line 2\n', 'line 3\n'] * 2)  # twice, never missing
        generations = {self.key: 0}
        # Only the ack from the second run is applied here.
        while not acks.empty():
            tail_files.apply_acks(acks, positions, generations, self.data)
        self.assertEqual(
            tail_files.load_checkpoint(self.data, mock.Mock())[self.key]['current_position'],
            self.log_file.stat().st_size,
        )

    def test_crash_while_the_server_is_failing_keeps_the_old_checkpoint(self):
        acks = queue.Queue()
        positions, batch = self.start()
        outcome = tail_files.send_batch(
            FakeSession([FakeResponse(503)] * 5), 'u', batch, acks, queue.Queue(),
            sleep_fn=lambda s: None, give_up=iter([False, False, True]).__next__,
        )
        self.assertEqual(outcome, tail_files.STOPPED)
        self.assertTrue(acks.empty())
        tail_files.apply_acks(acks, positions, {self.key: 0}, self.data)
        self.assertFalse(self.data.exists())  # nothing saved, restart reads from the old position
