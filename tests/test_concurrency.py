"""Queries must be answered while supplementary recording (补录) writes concurrently."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

from service.application import Application
from service.domain.workflow import ACTIONS, READ_ACTIONS, REPLAY_ACTIONS, configure

AT = 1796760000
BATCH = 40  # 每批40行


def catalog_rows():
    rows = [{"id": f"recv-{i:02d}", "kind": "receiver", "socket": "mini-a",
             "channel": "c1", "charge": 90, "enabled": True, "ports": 0} for i in range(BATCH)]
    for bank in range(4):
        rows.append({"id": f"bank-{bank}", "kind": "cradle", "socket": "mini-a",
                     "channel": "any", "charge": 90, "enabled": True, "ports": 12})
    return rows


def count_rows(revision):
    return [{"event": f"e{revision}-{i:02d}", "receiver": f"recv-{i:02d}",
             "cradle": f"bank-{i % 4}", "channel": "c1",
             "units": 1, "issued": 0, "returned": 0, "on_hand": 1} for i in range(BATCH)]


class ConcurrentReadWrite(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = Application(Path(directory.name) / "busy.sqlite3", configure, ACTIONS,
                               REPLAY_ACTIONS, read_actions=READ_ACTIONS)
        self.app.dispatch("stage-hearing-inventory", {"feed": "fleet", "rows": catalog_rows()})
        self.app.dispatch("publish-hearing-inventory",
                          {"feed": "fleet", "expected_version": 0, "reason": "交班"})
        self.record(1)

    def record(self, revision):
        return self.app.dispatch("measure-hearing-kit-stock", {
            "stream": "round", "inventory_version": 1, "revision": revision,
            "observed_at": AT + revision, "measurements": count_rows(revision)})[0]

    def compare(self, before, after):
        return self.app.dispatch("compare-measurement-frames",
                                 {"stream": "round", "before": before, "after": after})[0]

    def test_queries_answer_while_a_writer_holds_the_lock(self):
        self.record(2)
        with self.app.storage.connection() as blocker:
            blocker.execute("BEGIN IMMEDIATE")
            try:
                started = time.monotonic()
                delta = self.compare(1, 2)
                elapsed = time.monotonic() - started
            finally:
                blocker.rollback()
        self.assertIn("changed", delta)
        self.assertLess(elapsed, 2.0)  # far below the 5s busy timeout a queued read would hit

    def test_queries_answer_during_supplementary_recording(self):
        self.record(2)
        revisions, latencies, failures = [], [], []

        def keep_recording():
            for revision in range(3, 9):
                self.record(revision)
                revisions.append(revision)

        def keep_comparing():
            for _ in range(25):
                started = time.monotonic()
                try:
                    delta = self.compare(1, 2)
                    assert delta["before"] == 1 and delta["after"] == 2
                except Exception as exc:  # noqa: BLE001 - collected and asserted below
                    failures.append(repr(exc))
                latencies.append(time.monotonic() - started)

        with ThreadPoolExecutor(max_workers=5) as pool:
            writer = pool.submit(keep_recording)
            readers = [pool.submit(keep_comparing) for _ in range(4)]
            writer.result()
            for reader in readers:
                reader.result()
        self.assertEqual(failures, [])
        self.assertEqual(sorted(revisions), list(range(3, 9)))
        ordered = sorted(latencies)
        p95 = ordered[max(0, int(len(ordered) * 0.95) - 1)]
        self.assertLess(p95, 0.1, f"95% of 查差 queries must answer within 100ms, got {p95:.3f}s")

    def test_snapshot_reads_leave_no_audit_trail(self):
        self.record(2)
        before = self.app.recent_actions()
        self.compare(1, 2)
        self.app.dispatch("diagnose-incidents", {"stream": "round"})
        self.assertEqual(self.app.recent_actions(), before)
