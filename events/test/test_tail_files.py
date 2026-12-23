# Copyright (C) 2025 All rights reserved.
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

import importlib.util
import json
import queue
import tempfile
import unittest
from pathlib import Path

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

    def post(self, url, json=None, timeout=None):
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
