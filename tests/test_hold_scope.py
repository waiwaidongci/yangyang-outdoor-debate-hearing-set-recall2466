"""Per-machine hold scope: cleared machines keep shipping, held machines cannot sign out."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain.workflow import ACTIONS, READ_ACTIONS, REPLAY_ACTIONS, configure
from service.errors import ServiceError

AT = 1796760000


def asset(identifier, kind, channel, ports=0, charge=90):
    return {"id": identifier, "kind": kind, "socket": "mini-a", "channel": channel,
            "charge": charge, "enabled": True, "ports": ports}


def count_row(event, receiver, cradle, channel, on_hand=1, **extra):
    return {"event": event, "receiver": receiver, "cradle": cradle, "channel": channel,
            "units": 1, "issued": 0, "returned": 0, "on_hand": on_hand} | extra


class HoldScope(unittest.TestCase):
    """Two cabinets: bank-a holds green+amber (c1), bank-b holds blue (c2)."""

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = Application(Path(directory.name) / "hold.sqlite3", configure, ACTIONS,
                               REPLAY_ACTIONS, read_actions=READ_ACTIONS)
        self.app.dispatch("stage-hearing-inventory", {"feed": "cabinets", "rows": [
            asset("recv-green", "receiver", "c1"),
            asset("recv-amber", "receiver", "c1", charge=80),
            asset("recv-blue", "receiver", "c2"),
            asset("bank-a", "cradle", "any", ports=2),
            asset("bank-b", "cradle", "c2", ports=2),
        ]})
        self.app.dispatch("publish-hearing-inventory",
                          {"feed": "cabinets", "expected_version": 0, "reason": "交接清单"})
        self.rows = [count_row("g1", "recv-green", "bank-a", "c1"),
                     count_row("a1", "recv-amber", "bank-a", "c1"),
                     count_row("b1", "recv-blue", "bank-b", "c2")]
        self.measure(1, self.rows)

    def measure(self, revision, rows):
        return self.app.dispatch("measure-hearing-kit-stock", {
            "stream": "round", "inventory_version": 1, "revision": revision,
            "observed_at": AT + revision, "measurements": rows})[0]

    def recall(self, request_id, channels, sets):
        return self.app.dispatch("recall-hearing-pairs", {
            "request_id": request_id, "stream": "round", "channels": channels,
            "sets": sets, "minimum_charge": 10})[0]

    def release(self, request_id, option_id, receipt="ship-1"):
        return self.app.dispatch("release-hearing-set", {
            "receipt": receipt, "request_id": request_id, "operator": "lin-team",
            "option_id": option_id, "released_at": AT + 100})[0]

    def test_cleared_machine_in_same_cabinet_still_ships(self):
        # 一柜盘亏: green comes up short under a new transcription id.
        self.measure(2, [self.rows[0] | {"event": "g2", "on_hand": 0}, *self.rows[1:]])
        plan = self.recall("after-loss", ["c1"], 1)
        self.assertEqual(plan["status"], "ready")
        self.assertEqual(plan["held_machines"], ["recv-green"])
        offered = {pair["receiver"] for option in plan["options"] for pair in option["pairs"]}
        self.assertNotIn("recv-green", offered)
        self.assertIn("recv-amber", offered)
        self.assertEqual(self.release("after-loss", "recv-amber")["status"], "released")

    def test_held_machine_is_filtered_even_when_stock_looks_fine(self):
        # An unissued return keeps on_hand at 1, so ranking alone would offer it.
        suspicious = count_row("g2", "recv-green", "bank-a", "c1", units=0, returned=1)
        self.measure(2, [suspicious, *self.rows[1:]])
        plan = self.recall("suspect", ["c1"], 1)
        self.assertEqual(plan["held_machines"], ["recv-green"])
        offered = {pair["receiver"] for option in plan["options"] for pair in option["pairs"]}
        self.assertEqual(offered, {"recv-amber"})

    def test_late_recount_of_other_cabinet_keeps_original_recommendation_releasable(self):
        plan = self.recall("cabinet-a-plan", ["c1"], 1)
        self.assertEqual(plan["status"], "ready")
        # 晚到复点只涉及别柜 bank-b 的 blue（盘亏，换了抄录号）。
        self.measure(2, [*self.rows[:2], self.rows[2] | {"event": "b2", "on_hand": 0}])
        checked = self.app.dispatch("inspect-recommendation", {"request_id": "cabinet-a-plan"})[0]
        self.assertEqual(checked["validity"], "ready")
        self.assertEqual(self.release("cabinet-a-plan", "recv-green")["status"], "released")

    def test_recount_touching_recommended_machine_stales_it(self):
        self.recall("own-cabinet-plan", ["c1"], 1)
        self.measure(2, [self.rows[0] | {"event": "g9", "on_hand": 0}, *self.rows[1:]])
        with self.assertRaises(ServiceError) as failed:
            self.release("own-cabinet-plan", "recv-green")
        self.assertEqual(failed.exception.code, "measurements_moved")

    def test_renumbered_recount_keeps_original_recommendation_releasable(self):
        # 晚到复点只换抄录号，实测内容不变，不算新差额。
        self.recall("renumber-plan", ["c1"], 1)
        renamed = [row | {"event": f"{row['event']}-again"} for row in self.rows]
        self.measure(2, renamed)
        checked = self.app.dispatch("inspect-recommendation", {"request_id": "renumber-plan"})[0]
        self.assertEqual(checked["validity"], "ready")
        self.assertEqual(self.release("renumber-plan", "recv-green")["status"], "released")

    def test_machine_under_investigation_cannot_be_signed_out(self):
        self.recall("dup-plan", ["c1"], 1)
        # A duplicated listing holds the machine while its counted row is unchanged.
        self.measure(2, [self.rows[0], self.rows[0] | {"event": "g-copy"}, *self.rows[1:]])
        with self.assertRaises(ServiceError) as failed:
            self.release("dup-plan", "recv-green")
        self.assertEqual(failed.exception.code, "machine_held")
        self.assertIn("recv-green", str(failed.exception))
        # 同推荐里的其他机器不受影响，照常签出。
        self.assertEqual(self.release("dup-plan", "recv-amber", receipt="ship-2")["status"], "released")

    def test_surplus_in_one_cabinet_deficit_in_other_only_holds_those_machines(self):
        # 两柜一盈一亏: green 盘盈 at bank-a, blue 盘亏 at bank-b.
        self.measure(2, [self.rows[0] | {"event": "g2", "on_hand": 2},
                         self.rows[1],
                         self.rows[2] | {"event": "b2", "on_hand": 0}])
        plan = self.recall("mixed", ["c1"], 1)
        self.assertEqual(plan["held_machines"], ["recv-blue", "recv-green"])
        offered = {pair["receiver"] for option in plan["options"] for pair in option["pairs"]}
        self.assertEqual(offered, {"recv-amber"})
        self.assertEqual(self.release("mixed", "recv-amber")["status"], "released")
