"""Observation version continuity, replay and timestamp queries."""
from service.domain import observations
from service.errors import ServiceError
from tests.test_domain_workflow import Workbench


class MeasurementTests(Workbench):
    def test_order_of_independent_records_does_not_change_replay(self):
        first = self.start()
        retry = self.run_step(2, measurements=list(reversed(self.initial["measurements"])))
        self.assertEqual(first, retry)

    def test_same_revision_rejects_different_observation_time(self):
        self.start()
        with self.assertRaises(ServiceError) as failed:
            self.run_step(2, observed_at=self.at + 1)
        self.assertEqual(failed.exception.code, "measurement_conflict")

    def test_skip_and_reverse_observation_time_fail(self):
        self.start()
        for changes, name in (({"revision": 3}, "measurement_gap"), ({"observed_at": self.at - 1}, "measurement_clock")):
            with self.subTest(changes=changes), self.assertRaises(ServiceError) as failed:
                self.run_step(4, **changes)
            self.assertEqual(failed.exception.code, name)

    def test_snapshots_are_accessible_by_recording_time_and_content_difference(self):
        self.start()
        self.run_step(4)
        with self.app.storage.connection() as db:
            old = observations.by_time(db, {"stream": self.stream, "at": self.at})
            delta = observations.difference(db, {"stream": self.stream, "before": 1, "after": 2})
        self.assertEqual(old["revision"], 1)
        self.assertFalse(delta["same_evidence"])
        self.assertEqual(len(delta["changed"]), 1)

    def test_transcription_id_change_alone_is_not_a_difference(self):
        self.start()
        renamed = [row | {"event": f"{row['event']}-copy"} for row in self.initial["measurements"]]
        self.run_step(4, measurements=renamed)
        delta = self.app.dispatch("compare-measurement-frames",
                                  {"stream": self.stream, "before": 1, "after": 2})[0]
        self.assertEqual(delta["changed"], [])
        self.assertEqual(delta["introduced"], [])
        self.assertEqual(delta["removed"], [])
        self.assertFalse(delta["same_evidence"])

    def test_loss_to_surplus_flip_is_visible_per_machine(self):
        self.start()
        loss = [self.initial["measurements"][0] | {"event": "green-recount", "on_hand": 0},
                self.initial["measurements"][1]]
        self.run_step(4, measurements=loss)
        surplus = [loss[0] | {"event": "green-verify", "on_hand": 2}, loss[1]]
        self.run_step(8, measurements=surplus)
        delta = self.app.dispatch("compare-measurement-frames",
                                  {"stream": self.stream, "before": 2, "after": 3})[0]
        self.assertEqual(delta["introduced"], [])
        self.assertEqual(delta["removed"], [])
        self.assertEqual(len(delta["changed"]), 1)
        entry = delta["changed"][0]
        self.assertEqual(entry["subject"], "hearing-green")
        self.assertEqual((entry["before"]["balance"], entry["after"]["balance"]), (1, -1))
        self.assertNotIn("event", entry["before"])

    def test_duplicate_observation_key_is_rejected_atomically(self):
        self.start()
        twice = [self.initial["measurements"][0]] * 2
        with self.assertRaises(ServiceError) as failed:
            self.run_step(4, measurements=twice)
        self.assertEqual(failed.exception.status, 422)
        with self.app.storage.connection() as db:
            self.assertEqual(observations.current_version(db, self.stream).revision, 1)
