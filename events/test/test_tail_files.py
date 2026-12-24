# Copyright (C) 2025 All rights reserved.
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

import importlib.util
import json
import logging
import time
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
        ({'text': 'one\n'}, filename, generation, 4, 'w4'),
        ({'text': 'two\n'}, filename, generation, 8, 'w8'),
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
        self.assertEqual(acks.get_nowait(), ('/log/a.log', 0, 8, 'w8'))
        self.assertTrue(acks.empty())

    def make_log(self, tmp, size=600):
        path = Path(tmp) / 'a.log'
        path.write_text(''.join(f'{n:03d} ' + 'x' * 95 + '\n' for n in range(size // 100 + 1)))
        return path

    def entry_for(self, path):
        return {'current_position': 0, 'hash': tail_files.fingerprint(path), 'window': None}

    def test_checkpoint_does_not_move_without_an_ack(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_file = Path(tmp) / 'positions.json'
            path = self.make_log(tmp)
            positions = {str(path): self.entry_for(path)}
            changed = tail_files.apply_acks(queue.Queue(), positions, {str(path): 0}, data_file)
            self.assertFalse(changed)
            self.assertFalse(data_file.exists())

    def test_ack_moves_and_saves_the_checkpoint_with_its_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_file = Path(tmp) / 'positions.json'
            path = self.make_log(tmp)
            key = str(path)
            positions = {key: self.entry_for(path)}
            acks = queue.Queue()
            acks.put((key, 0, 300, 'w300'))
            acks.put((key, 0, 200, 'w200'))  # older ack must not move it back
            tail_files.apply_acks(acks, positions, {key: 0}, data_file)
            self.assertEqual(positions[key]['current_position'], 300)
            self.assertEqual(positions[key]['window'], 'w300')
            saved = json.loads(data_file.read_text())
            self.assertEqual(saved[key]['current_position'], 300)

    def test_ack_for_a_rolled_file_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_file = Path(tmp) / 'positions.json'
            path = self.make_log(tmp)
            key = str(path)
            positions = {key: self.entry_for(path)}
            acks = queue.Queue()
            acks.put((key, 0, 300, 'w300'))
            tail_files.apply_acks(acks, positions, {key: 1}, data_file)
            self.assertEqual(positions[key]['current_position'], 0)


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
        self.assertEqual(acks.get_nowait(), ('/log/a.log', 0, 8, 'w8'))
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
        def give_up(extra=0):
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
        self.assertEqual(acks.get_nowait(), ('/log/a.log', 0, 8, 'w8'))

    def test_sender_gives_up_after_the_drain_time_when_the_server_is_down(self):
        session = FakeSession([FakeResponse(503)] * 10000)
        thread, acks = self.run_sender(session, entries(), lambda stop: stop.set(), 1)
        self.assertFalse(thread.is_alive())
        self.assertTrue(acks.empty())  # nothing was delivered, so the checkpoint stays put


class RecordReadingTests(unittest.TestCase):
    def read(self, text, max_chars=20):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'f.log'
            path.write_bytes(text.encode())
            with path.open('rb') as fin:
                return [(line, end) for line, end, window in tail_files.read_complete_lines(fin, max_chars)]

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
        positions = {'/a': {'current_position': 5, 'hash': 'h', 'window': 'w'}}
        tail_files.save_checkpoint(self.data, positions)
        self.assertEqual(tail_files.load_checkpoint(self.data, self.log), positions)
        self.assertEqual([p.name for p in self.dir.iterdir()], ['tail-files.json'])  # no temp file left

    def test_a_crash_while_saving_leaves_the_old_checkpoint(self):
        old = {'/a': {'current_position': 5, 'hash': 'h', 'window': 'w'}}
        tail_files.save_checkpoint(self.data, old)
        with mock.patch.object(tail_files.os, 'replace', side_effect=OSError('crash')):
            with self.assertRaises(OSError):
                tail_files.save_checkpoint(self.data, {'/a': {'current_position': 99, 'hash': 'h', 'window': 'w'}})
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
            '/ok': {'current_position': 0, 'hash': None},
            '/neg': {'current_position': -1, 'hash': 'h'},
            '/str': {'current_position': '4', 'hash': 'h'},
            '/none': 7,
        }))
        self.assertEqual(
            tail_files.load_checkpoint(self.data, self.log),
            {'/ok': {'current_position': 0, 'hash': None, 'window': None}},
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

    def entry(self, path, position):
        return {
            'current_position': position,
            'hash': tail_files.fingerprint(path),
            'window': tail_files.window_fingerprint(path, position),
        }

    def check(self, path, entry, read_position):
        return tail_files.is_rotated(
            entry, tail_files.fingerprint(path), read_position, path.stat().st_size, path
        )

    def test_replaced_file_is_found_even_when_it_is_bigger(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'f.log'
            path.write_text('a' * 300)
            entry = self.entry(path, 300)
            path.write_text('b' * 900)  # a new file, larger than the saved position
            self.assertTrue(self.check(path, entry, 300))

    def test_replacement_with_the_same_first_256_bytes_is_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'f.log'
            head = 'H' * 256
            path.write_text(head + 'old content line one\n' * 20)
            size = path.stat().st_size
            entry = self.entry(path, size)
            # Same head, different body, at least as large as the saved offset.
            path.write_text(head + 'new content line two\n' * 20 + 'and more\n' * 5)
            self.assertGreaterEqual(path.stat().st_size, size)
            self.assertEqual(entry['hash'], tail_files.fingerprint(path))  # the head hash alone is fooled
            self.assertTrue(self.check(path, entry, size))

    def test_growing_file_is_not_rotated(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'f.log'
            path.write_text('a' * 300)
            entry = self.entry(path, 300)
            with path.open('a') as f:
                f.write('more lines\n')
            self.assertFalse(self.check(path, entry, 300))

    def test_truncated_file_is_rotated(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'f.log'
            path.write_text('a' * 300)
            entry = self.entry(path, 300)
            path.write_text('a' * 256)
            self.assertTrue(self.check(path, entry, 300))

    def test_window_fingerprint_needs_the_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'f.log'
            path.write_text('a' * 100)
            self.assertIsNone(tail_files.window_fingerprint(path, 0))
            self.assertIsNone(tail_files.window_fingerprint(path, 500))
            self.assertIsNotNone(tail_files.window_fingerprint(path, 100))


class CrashTests(unittest.TestCase):
    """Run the read, send and save steps by hand and stop between them."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.log_file = self.dir / 'app.log'
        self.log_file.write_text(''.join(f'line {n} ' + 'z' * 90 + '\n' for n in range(1, 4)) + 'tail ' * 10 + '\n')
        self.data = self.dir / 'tail-files.json'
        self.key = str(self.log_file)

    def start(self):
        """Start the way main() does: load the checkpoint, read from it."""
        positions = tail_files.load_checkpoint(self.data, mock.Mock())
        positions.setdefault(
            self.key, {'current_position': 0, 'hash': tail_files.fingerprint(self.log_file), 'window': None}
        )
        with self.log_file.open('rb') as fin:
            fin.seek(positions[self.key]['current_position'])
            batch = [
                ({'text': line}, self.key, 0, end, window)
                for line, end, window in tail_files.read_complete_lines(fin)
            ]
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
        lines = self.log_file.read_text().splitlines(keepends=True)
        self.assertEqual(stored, lines * 2)  # twice, never missing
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
            sleep_fn=lambda s: None, give_up=lambda extra=0, it=iter([False, False, True]): next(it),
        )
        self.assertEqual(outcome, tail_files.STOPPED)
        self.assertTrue(acks.empty())
        tail_files.apply_acks(acks, positions, {self.key: 0}, self.data)
        self.assertFalse(self.data.exists())  # nothing saved, restart reads from the old position


class ShutdownRoundTwoTests(unittest.TestCase):
    """The producer, the sender's signals and Retry-After while stopping."""

    def test_producer_does_not_wait_for_good_on_a_full_queue(self):
        full = queue.Queue(maxsize=1)
        full.put('x')
        calls = {'stop': 0, 'full': 0}

        def should_stop():
            calls['stop'] += 1
            return calls['stop'] > 3  # for example: the sender process has died

        def on_full():
            calls['full'] += 1

        started = time.monotonic()
        ok = tail_files.put_with_stop(full, 'y', should_stop, on_full, timeout=0.05)
        self.assertFalse(ok)
        self.assertEqual(calls['full'], 3)
        self.assertLess(time.monotonic() - started, 5)

    def test_producer_puts_when_there_is_room(self):
        q = queue.Queue(maxsize=1)
        self.assertTrue(tail_files.put_with_stop(q, 'y', lambda: False, lambda: None, timeout=0.05))
        self.assertEqual(q.get_nowait(), 'y')

    def test_sender_replaces_inherited_signal_handlers(self):
        import signal
        seen = {}
        def fake_signal(number, handler):
            seen[number] = handler
        with mock.patch.object(tail_files.signal, 'signal', fake_signal), \
                mock.patch.object(tail_files, 'send_to_delve') as sender:
            tail_files.sender_process_main(1, 2, 3)
        self.assertEqual(seen[signal.SIGTERM], signal.SIG_IGN)
        self.assertEqual(seen[signal.SIGINT], signal.SIG_IGN)
        sender.assert_called_once_with(1, 2, 3)

    def test_sender_exits_when_the_parent_is_gone(self):
        import threading
        dead_parent = mock.Mock()
        dead_parent.is_alive.return_value = False
        with mock.patch.object(tail_files.multiprocessing, 'parent_process', return_value=dead_parent):
            thread = threading.Thread(
                target=tail_files.send_to_delve,
                args=(queue.Queue(), queue.Queue(), queue.Queue(), 'u', True, None, 10, None, threading.Event()),
                kwargs={'session': FakeSession([])},
                daemon=True,
            )
            thread.start()
            thread.join(10)
        self.assertFalse(thread.is_alive())

    def run_stopped_sender(self, retry_after, drain_timeout, stop_after=0.3):
        import threading
        event_queue, logs, acks = queue.Queue(), queue.Queue(), queue.Queue()
        for item in entries():
            event_queue.put(item)
        times = []

        class TimedSession(FakeSession):
            def post(self, url, json=None, timeout=None, allow_redirects=True):
                times.append(time.monotonic())
                return super().post(url, json=json, timeout=timeout, allow_redirects=allow_redirects)

        session = TimedSession([FakeResponse(429, {'Retry-After': str(retry_after)}), FakeResponse(201)])
        stop = threading.Event()
        thread = threading.Thread(
            target=tail_files.send_to_delve,
            args=(event_queue, logs, acks, 'u', True, None, 2, None, stop),
            kwargs={'drain_timeout': drain_timeout, 'session': session},
            daemon=True,
        )
        thread.start()
        time.sleep(stop_after)  # the first post has failed and the sender is waiting
        stop.set()
        thread.join(20)
        messages = []
        while not logs.empty():
            messages.append(logs.get_nowait()[1])
        return thread, times, acks, messages

    def test_stop_during_a_retry_after_wait_still_waits_the_full_time(self):
        thread, times, acks, _ = self.run_stopped_sender(retry_after=2, drain_timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(times), 2)
        self.assertGreaterEqual(times[1] - times[0], 1.9)  # not cut short at the stop
        self.assertEqual(acks.get_nowait(), ('/log/a.log', 0, 8, 'w8'))

    def test_retry_after_longer_than_the_drain_time_is_not_tried_early_and_is_logged(self):
        thread, times, acks, messages = self.run_stopped_sender(retry_after=100, drain_timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(times), 1)  # no early second try
        self.assertTrue(acks.empty())
        self.assertTrue(any('unsent' in m for m in messages), messages)


class CheckpointRoundTwoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.data = self.dir / 'tail-files.json'

    def test_offset_without_a_fingerprint_restarts_from_zero_and_says_so(self):
        self.data.write_text(json.dumps({
            '/no_hash': {'current_position': 500, 'hash': None, 'window': None},
            '/no_window': {'current_position': 500, 'hash': 'h'},
            '/old_format': {'current_position': 500, 'hash': 'h', 'window': None},
            '/ok': {'current_position': 500, 'hash': 'h', 'window': 'w'},
            '/zero': {'current_position': 0, 'hash': None},
        }))
        log = mock.Mock()
        positions = tail_files.load_checkpoint(self.data, log)
        self.assertEqual(set(positions), {'/ok', '/zero'})  # the others start at 0 in main()
        self.assertEqual(log.warning.call_count, 3)
        self.assertIn('from the start', log.warning.call_args[0][0])

    def test_directory_is_synced_after_the_checkpoint_replace(self):
        with mock.patch.object(tail_files, 'sync_directory') as sync:
            tail_files.save_checkpoint(self.data, {})
        sync.assert_called_once_with(str(self.dir))

    def test_dead_letter_directory_is_synced_on_every_write(self):
        dead = self.dir / 'dead.jsonl'
        with mock.patch.object(tail_files, 'sync_directory') as sync:
            self.assertTrue(tail_files.write_dead_letter(dead, [{'t': 1}], 400))
            self.assertTrue(tail_files.write_dead_letter(dead, [{'t': 2}], 400))
        self.assertEqual(sync.call_count, 2)

    def test_sync_directory_reports_what_it_did(self):
        import os
        if os.name == 'nt':
            self.assertFalse(tail_files.sync_directory(str(self.dir)))  # not possible here, skipped
        else:
            self.assertTrue(tail_files.sync_directory(str(self.dir)))
            with self.assertRaises(OSError):
                tail_files.sync_directory(str(self.dir / 'missing'))


class BlockedSenderWarningTests(unittest.TestCase):
    def test_warns_once_per_interval(self):
        logs = queue.Queue()
        state = {}
        now = [1000.0]
        clock = lambda: now[0]
        for _ in range(5):
            tail_files.warn_blocked(logs, 401, state, interval=300, clock=clock)
            now[0] += 10
        self.assertEqual(logs.qsize(), 1)
        level, message = logs.get_nowait()
        self.assertEqual(level, logging.WARNING)
        self.assertIn('credentials', message)
        now[0] += 400
        tail_files.warn_blocked(logs, 401, state, interval=300, clock=clock)
        self.assertEqual(logs.qsize(), 1)

    def test_401_and_403_are_retried_and_warned_about(self):
        logs = queue.Queue()
        tail_files._auth_warning_state.clear()
        session = FakeSession([FakeResponse(401), FakeResponse(403), FakeResponse(401), FakeResponse(201)])
        outcome = tail_files.deliver_batch(
            session, 'u', [{'text': 'x'}], logs, sleep_fn=lambda s: None
        )
        self.assertEqual(outcome, tail_files.DELIVERED)
        warnings = []
        while not logs.empty():
            level, message = logs.get_nowait()
            if level == logging.WARNING:
                warnings.append(message)
        self.assertEqual(len(warnings), 1)  # three blocked tries, one warning
        self.assertIn('block delivery', warnings[0])


class LateAckAfterRotationTests(unittest.TestCase):
    """A batch is pending when the file is replaced. Its ack must not skip the new file."""

    HEAD = 'H' * 256 + '\n'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.path = self.dir / 'app.log'
        self.key = str(self.path)
        self.data = self.dir / 'tail-files.json'
        self.log = mock.Mock()
        self.write(['old line %02d ' % n + 'o' * 40 for n in range(10)])
        self.positions = {self.key: {
            'current_position': 0, 'hash': tail_files.fingerprint(self.path), 'window': None,
        }}
        self.read_positions = {self.key: 0}
        self.read_windows = {self.key: None}
        self.generations = {self.key: 0}

    def write(self, lines):
        self.path.write_text(self.HEAD + ''.join(line + '\n' for line in lines))

    def read_all(self):
        position = self.read_positions[self.key]
        batch = []
        with self.path.open('rb') as fin:
            fin.seek(position)
            for line, end, window in tail_files.read_complete_lines(fin):
                batch.append(({'text': line}, self.key, self.generations[self.key], end, window))
        if batch:
            self.read_positions[self.key] = batch[-1][3]
            self.read_windows[self.key] = batch[-1][4]
        return batch

    def loop_step(self, acks):
        """What the main loop does each pass: take acks, then check the file."""
        tail_files.apply_acks(acks, self.positions, self.generations, self.data)
        size = self.path.stat().st_size
        return tail_files.check_rotation(
            self.key, self.path, size, tail_files.fingerprint(self.path), self.positions,
            self.read_positions, self.read_windows, self.generations, self.data, self.log,
        )

    def test_late_ack_from_the_old_file_does_not_skip_the_start_of_the_new_file(self):
        batch = self.read_all()  # read from the old file, delivery still pending
        self.assertEqual(len(batch), 11)
        acks = queue.Queue()
        tail_files.send_batch(FakeSession([FakeResponse(201)]), 'u', batch, acks, queue.Queue())
        # The file is replaced (same first 256 bytes, longer) before the ack is looked at.
        self.write(['new line %02d ' % n + 'n' * 60 for n in range(30)])
        self.assertGreater(self.path.stat().st_size, batch[-1][3])
        start = self.loop_step(acks)  # the late ack arrives, then the file is checked
        self.assertEqual(start, 0)  # the new file is read from its first byte
        self.assertEqual(self.positions[self.key]['current_position'], 0)
        new_batch = self.read_all()
        self.assertEqual(new_batch[0][0]['text'], self.HEAD)
        self.assertEqual(len(new_batch), 31)  # no line of the new file skipped
        self.assertEqual(self.generations[self.key], 1)

    def test_ack_after_the_rotation_was_seen_is_ignored(self):
        batch = self.read_all()
        acks = queue.Queue()
        tail_files.send_batch(FakeSession([FakeResponse(201)]), 'u', batch, acks, queue.Queue())
        self.write(['new line %02d ' % n + 'n' * 60 for n in range(30)])
        self.read_positions[self.key] = batch[-1][3]
        size = self.path.stat().st_size
        tail_files.check_rotation(  # the rotation is seen first
            self.key, self.path, size, tail_files.fingerprint(self.path), self.positions,
            self.read_positions, self.read_windows, self.generations, self.data, self.log,
        )
        tail_files.apply_acks(acks, self.positions, self.generations, self.data)  # then the late ack
        self.assertEqual(self.positions[self.key]['current_position'], 0)

    def test_ack_window_describes_the_file_that_was_read(self):
        batch = self.read_all()
        end, window = batch[-1][3], batch[-1][4]
        self.assertEqual(window, tail_files.window_fingerprint(self.path, end))
        self.write(['other ' * 20 for _ in range(30)])  # same head, other body
        self.assertNotEqual(window, tail_files.window_fingerprint(self.path, end))

    def test_a_growing_file_keeps_its_position(self):
        batch = self.read_all()
        acks = queue.Queue()
        tail_files.send_batch(FakeSession([FakeResponse(201)]), 'u', batch, acks, queue.Queue())
        with self.path.open('a') as f:
            f.write('one more line\n')
        self.loop_step(acks)
        self.assertEqual(self.positions[self.key]['current_position'], batch[-1][3])
        self.assertEqual(self.generations[self.key], 0)


class DurabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_dead_letter_retry_after_a_failed_sync_syncs_again_before_it_reports_success(self):
        dead = self.dir / 'dead.jsonl'
        sync = mock.Mock(side_effect=[OSError('disk'), True])
        with mock.patch.object(tail_files, 'sync_directory', sync):
            self.assertFalse(tail_files.write_dead_letter(dead, [{'t': 1}], 400))  # file exists now
            self.assertTrue(dead.exists())
            self.assertTrue(tail_files.write_dead_letter(dead, [{'t': 1}], 400))
        self.assertEqual(sync.call_count, 2)  # the second success came after a real sync

    def test_batch_is_not_acknowledged_while_the_dead_letter_sync_fails(self):
        dead = self.dir / 'dead.jsonl'
        acks = queue.Queue()
        session = FakeSession([FakeResponse(400), FakeResponse(400)])
        sync = mock.Mock(side_effect=[OSError('disk'), True])
        with mock.patch.object(tail_files, 'sync_directory', sync):
            outcome = tail_files.send_batch(
                session, 'u', entries(), acks, queue.Queue(), sleep_fn=lambda s: None, dead_letter_file=dead
            )
        self.assertEqual(outcome, tail_files.DEAD_LETTERED)
        self.assertEqual(len(session.posted), 2)  # tried again after the failed sync
        self.assertEqual(acks.qsize(), 1)

    def make(self):
        path = self.dir / 'a.log'
        path.write_text('x' * 300)
        key = str(path)
        positions = {key: {'current_position': 0, 'hash': tail_files.fingerprint(path), 'window': None}}
        return key, positions, self.dir / 'tail-files.json'

    def test_offset_does_not_move_while_the_checkpoint_sync_fails(self):
        key, positions, data = self.make()
        acks = queue.Queue()
        acks.put((key, 0, 200, 'w200'))
        carry, warnings = {}, []
        with mock.patch.object(tail_files, 'sync_directory', side_effect=OSError('disk')):
            moved = tail_files.apply_acks(acks, positions, {key: 0}, data, carry, warnings.append)
        self.assertFalse(moved)
        self.assertEqual(positions[key]['current_position'], 0)  # in memory too
        self.assertEqual(len(warnings), 1)
        self.assertIn(key, carry)  # kept for the next try
        # The next pump, with the folder flush working, moves it.
        with mock.patch.object(tail_files, 'sync_directory', return_value=True):
            moved = tail_files.apply_acks(queue.Queue(), positions, {key: 0}, data, carry, warnings.append)
        self.assertTrue(moved)
        self.assertEqual(positions[key]['current_position'], 200)
        self.assertEqual(carry, {})

    def test_save_checkpoint_reports_a_failed_directory_sync(self):
        with mock.patch.object(tail_files, 'sync_directory', side_effect=OSError('disk')):
            with self.assertRaises(OSError):
                tail_files.save_checkpoint(self.dir / 'tail-files.json', {})


class StopFlagTests(unittest.TestCase):
    def test_flag_holds_no_lock(self):
        import threading
        flag = tail_files.StopFlag()
        lock_types = (threading.Event, threading.Condition, type(threading.Lock()), type(threading.RLock()))
        self.assertFalse([v for v in vars(flag).values() if isinstance(v, lock_types)])

    def test_handler_stops_a_thread_that_is_waiting_on_the_flag(self):
        import threading
        flag = tail_files.StopFlag()
        handler = tail_files.make_stop_handler(flag)
        done = []
        waiter = threading.Thread(target=lambda: done.append(flag.wait(30)), daemon=True)
        waiter.start()
        time.sleep(0.3)
        started = time.monotonic()
        handler(2, None)  # what a signal does
        waiter.join(5)
        self.assertFalse(waiter.is_alive())
        self.assertEqual(done, [True])
        self.assertLess(time.monotonic() - started, 2)

    def test_handler_returns_while_a_thread_holds_the_lock_of_a_threading_event(self):
        """The handler of an Event-based flag would wait for this lock. This one must not."""
        import threading
        flag = tail_files.StopFlag()
        handler = tail_files.make_stop_handler(flag)
        event = threading.Event()  # stands for the old flag. Its lock is taken, as inside Event.wait.
        with event._cond:
            thread = threading.Thread(target=handler, args=(15, None), daemon=True)
            thread.start()
            thread.join(2)
            self.assertFalse(thread.is_alive())
        self.assertTrue(flag.is_set())

    def test_a_real_signal_ends_the_wait(self):
        import signal, threading
        flag = tail_files.StopFlag()
        previous = signal.signal(signal.SIGINT, tail_files.make_stop_handler(flag))
        self.addCleanup(signal.signal, signal.SIGINT, previous)
        timer = threading.Timer(0.3, lambda: signal.raise_signal(signal.SIGINT))
        timer.start()
        started = time.monotonic()
        self.assertTrue(flag.wait(20))
        self.assertLess(time.monotonic() - started, 5)

    def test_wait_times_out(self):
        flag = tail_files.StopFlag()
        started = time.monotonic()
        self.assertFalse(flag.wait(0.3))
        self.assertTrue(0.25 <= time.monotonic() - started < 3)


class DroppedWarningTests(unittest.TestCase):
    def test_a_warning_the_log_queue_dropped_is_tried_again(self):
        full = queue.Queue(maxsize=1)
        full.put('busy')
        state = {}
        tail_files.warn_blocked(full, 401, state, interval=300, clock=lambda: 1000.0)
        self.assertEqual(state, {})  # not delivered, so not counted as sent
        full.get_nowait()
        tail_files.warn_blocked(full, 401, state, interval=300, clock=lambda: 1001.0)
        self.assertEqual(state['last'], 1001.0)
        self.assertEqual(full.qsize(), 1)


class CheckpointFlushOrderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.data = self.dir / 'tail-files.json'
        self.old = {'/a': {'current_position': 5, 'hash': 'h', 'window': 'w'}}
        self.new = {'/a': {'current_position': 99, 'hash': 'h', 'window': 'w2'}}

    def test_data_is_flushed_before_the_replace_and_the_folder_after(self):
        calls = []
        real_fsync, real_replace = tail_files.os.fsync, tail_files.os.replace
        with mock.patch.object(tail_files.os, 'fsync', side_effect=lambda fd: (calls.append('fsync'), real_fsync(fd))[1]), \
                mock.patch.object(tail_files.os, 'replace', side_effect=lambda a, b: (calls.append('replace'), real_replace(a, b))[1]), \
                mock.patch.object(tail_files, 'sync_directory', side_effect=lambda d: calls.append('sync_directory')):
            tail_files.save_checkpoint(self.data, self.new)
        self.assertEqual(calls, ['fsync', 'replace', 'sync_directory'])

    def test_failed_folder_flush_leaves_the_old_checkpoint_on_disk(self):
        tail_files.save_checkpoint(self.data, self.old)
        sync = mock.Mock(side_effect=[OSError('disk'), True])
        with mock.patch.object(tail_files, 'sync_directory', sync):
            with self.assertRaises(OSError):
                tail_files.save_checkpoint(self.data, self.new)
        # A restart now loads the old offset, not the new one.
        self.assertEqual(tail_files.load_checkpoint(self.data, mock.Mock()), self.old)

    def test_failed_folder_flush_of_a_first_checkpoint_leaves_none(self):
        with mock.patch.object(tail_files, 'sync_directory', side_effect=OSError('disk')):
            with self.assertRaises(OSError):
                tail_files.save_checkpoint(self.data, self.new)
        self.assertFalse(self.data.exists())
        self.assertEqual(tail_files.load_checkpoint(self.data, mock.Mock()), {})

    def test_offset_stays_old_in_memory_and_on_disk_after_a_failed_flush(self):
        path = self.dir / 'a.log'
        path.write_text('x' * 300)
        key = str(path)
        positions = {key: {'current_position': 0, 'hash': tail_files.fingerprint(path), 'window': None}}
        tail_files.save_checkpoint(self.data, positions)
        acks = queue.Queue()
        acks.put((key, 0, 200, 'w200'))
        sync = mock.Mock(side_effect=[OSError('disk'), True])
        with mock.patch.object(tail_files, 'sync_directory', sync):
            moved = tail_files.apply_acks(acks, positions, {key: 0}, self.data, {}, lambda m: None)
        self.assertFalse(moved)
        self.assertEqual(positions[key]['current_position'], 0)
        self.assertEqual(tail_files.load_checkpoint(self.data, mock.Mock())[key]['current_position'], 0)


class TokenRedirectTests(unittest.TestCase):
    """A real redirect between two local servers: the second must never get the secret."""

    def serve(self, handler):
        import http.server, threading
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def check(self, status):
        import http.server
        seen = []

        class Target(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append(self.rfile.read(int(self.headers.get('Content-Length', 0))))
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(b'{"access_token": "t", "expires_in": 60}')

            def log_message(self, *a):
                pass

        target = self.serve(Target)

        class Redirector(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get('Content-Length', 0)))
                self.send_response(status)
                self.send_header('Location', f'http://127.0.0.1:{target.server_port}/token')
                self.end_headers()

            def log_message(self, *a):
                pass

        redirector = self.serve(Redirector)
        auth = tail_files.ClientCredentialsAuth(
            f'http://127.0.0.1:{redirector.server_port}/token', 'delve-ingest', 'the-secret'
        )
        with self.assertRaises(requests.HTTPError) as ctx:
            auth._fetch()
        self.assertIn('redirect', str(ctx.exception).lower())
        self.assertEqual(seen, [])  # the secret never reached the second server
        self.assertIsNone(auth._token)

    def test_307_is_an_error_and_is_not_followed(self):
        self.check(307)

    def test_308_is_an_error_and_is_not_followed(self):
        self.check(308)

    def test_302_is_an_error_too(self):
        self.check(302)
