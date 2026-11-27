"""Delivery tests. SQLite cases exercise actual disk I/O; callback tests isolate RabbitMQ."""

import json
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from shopfast import events


def event(event_id="29fd5848-7b77-43a8-be58-e4e660487466"):
    return {"event_id": event_id, "user_id": "U001", "product_id": "P001",
            "type": "click", "timestamp": "2026-11-26T12:32:21-03:00", "schema_version": 1}


class LocalDeliveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "events.sqlite3"
        env = patch.dict(os.environ, {"SHOPFAST_EVENT_MODE": "sqlite",
                                      "SHOPFAST_SQLITE_PATH": str(self.path)})
        env.start()
        self.addCleanup(env.stop)

    def test_acknowledged_event_survives_reopen_then_reaches_sink(self):
        item = event()
        events.get_publisher().publish(item)
        self.assertEqual(events.local_stats(self.path), {"outbox": 1, "interactions": 0, "dead_letters": 0})
        self.assertEqual(events.drain_local(self.path), 1)
        with closing(sqlite3.connect(self.path)) as db:
            stamp, body = db.execute("SELECT occurred_at, payload FROM interactions").fetchone()
        self.assertEqual(stamp, "2026-11-26 15:32:21.000000")
        self.assertEqual(json.loads(body), item)

    def test_duplicate_delivery_keeps_one_interaction(self):
        for _ in range(2):
            events.get_publisher().publish(event())
        self.assertEqual(events.drain_local(self.path), 2)
        self.assertEqual(events.local_stats(self.path), {"outbox": 0, "interactions": 1, "dead_letters": 0})

    def test_bad_event_is_quarantined_and_next_event_survives(self):
        events.get_publisher().publish({"event_id": "invalid"})
        events.get_publisher().publish(event())
        events.drain_local(self.path)
        self.assertEqual(events.local_stats(self.path), {"outbox": 0, "interactions": 1, "dead_letters": 1})

    def test_sink_failure_leaves_the_original_pending(self):
        events.get_publisher().publish(event())
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TRIGGER temporary_failure BEFORE INSERT ON interactions
                       BEGIN SELECT RAISE(ABORT, 'disk error'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            events.drain_local(self.path)
        self.assertEqual(events.local_stats(self.path)["outbox"], 1)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP TRIGGER temporary_failure")
        self.assertEqual(events.drain_local(self.path), 1)

    def test_concurrent_drains_do_not_double_count(self):
        for sequence in range(20):
            events.get_publisher().publish(event(str(sequence)))
        with ThreadPoolExecutor(max_workers=2) as pool:
            counts = list(pool.map(events.drain_local, [self.path, self.path]))
        self.assertEqual(sum(counts), 20)
        self.assertEqual(events.local_stats(self.path)["interactions"], 20)

    def test_storage_failure_is_reported_as_unavailable(self):
        self.path.mkdir()
        with self.assertRaises(events.PublishUnavailable):
            events.get_publisher().publish(event())


class RabbitCallbackTests(unittest.TestCase):
    def setUp(self):
        self.trace = Mock()
        self.channel = self.trace.channel
        self.sink = self.trace.sink
        self.envelope = SimpleNamespace(delivery_tag=15)
        self.properties = SimpleNamespace(headers={"attempt": 1}, message_id=event()["event_id"])
        self.body = json.dumps(event()).encode()

    def deliver(self):
        events._deliver(self.channel, self.envelope, self.properties, self.body, self.sink, self.trace.send)

    def test_commit_precedes_ack(self):
        self.deliver()
        self.assertEqual([action[0] for action in self.trace.mock_calls], ["sink.persist", "channel.basic_ack"])

    def test_unavailable_sink_republishes_before_ack(self):
        self.sink.persist.side_effect = ConnectionError()
        with self.assertLogs(events.LOGGER, level="WARNING"):
            self.deliver()
        self.assertEqual([action[0] for action in self.trace.mock_calls],
                         ["sink.persist", "send", "channel.basic_ack"])
        args = self.trace.send.call_args.args
        self.assertEqual((args[1], args[3]["attempt"]), (events.QUEUE, 2))

    def test_final_failure_goes_to_dead_letter_queue(self):
        self.properties.headers["attempt"] = events.MAX_ATTEMPTS
        self.sink.persist.side_effect = ConnectionError()
        with self.assertLogs(events.LOGGER, level="WARNING"):
            self.deliver()
        self.assertEqual(self.trace.send.call_args.args[1], events.DEAD_QUEUE)
        self.channel.basic_ack.assert_called_once_with(delivery_tag=15)

    def test_unconfirmed_republish_leaves_original_unacknowledged(self):
        self.sink.persist.side_effect = ConnectionError()
        self.trace.send.side_effect = OSError()
        with self.assertLogs(events.LOGGER, level="WARNING"), self.assertRaises(OSError):
            self.deliver()
        self.channel.basic_ack.assert_not_called()


if __name__ == "__main__":
    unittest.main()

