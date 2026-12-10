"""Connect measured operation evidence to incident reports and live decisions."""
from . import diagnostics, dispatches, inventory, observations
from . import hearing_pairs as rules


def configure(db):
    inventory.configure(db)
    observations.configure(db)
    diagnostics.configure(db)
    dispatches.configure(db)


def stage(db, data):
    return inventory.stage(db, data, rules.asset)


def record(db, data):
    frame = observations.append(db, data, rules.measurement)
    return diagnostics.report(db, frame, rules.analyze)


def recommend(db, data):
    return dispatches.compose(db, data, rules)


def release(db, data):
    return dispatches.release(db, data, rules)


def inspect_recommendation(db, data):
    return dispatches.inspect(db, data, rules)


def inspect_release(db, data):
    return dispatches.receipt_detail(db, data, rules)


def compare_frames(db, data):
    """查差: align two count sheets by machine, transcription ids excluded."""
    return observations.difference(db, data, rules.stock_key, rules.stock_summary)


ACTIONS = {
    "stage-hearing-inventory": stage,
    "publish-hearing-inventory": inventory.publish,
    "measure-hearing-kit-stock": record,
    "recall-hearing-pairs": recommend,
    "release-hearing-set": release,
    "inventory-history": inventory.history,
    "diagnose-incidents": diagnostics.review,
    "incident-history": diagnostics.events,
    "compare-invariant-residuals": diagnostics.drift,
    "list-inventory-incidents": diagnostics.open_by_inventory,
    "list-measurement-frames": observations.history,
    "list-measurement-streams": observations.streams,
    "inspect-measurements-at": observations.by_time,
    "compare-measurement-frames": compare_frames,
    "inspect-recommendation": inspect_recommendation,
    "inspect-release": inspect_release,
    "list-releases": dispatches.release_history,
    **getattr(rules, "ACTIONS", {}),
}

REPLAY_ACTIONS = set()

# Query-only actions run as consistent snapshot reads: they take no write
# reservation and leave no audit row, so 补录 writes never block 查差 queries.
READ_ACTIONS = {
    "inventory-history",
    "diagnose-incidents",
    "incident-history",
    "compare-invariant-residuals",
    "list-inventory-incidents",
    "list-measurement-frames",
    "list-measurement-streams",
    "inspect-measurements-at",
    "compare-measurement-frames",
    "inspect-recommendation",
    "inspect-release",
    "list-releases",
    "inspect-hearing-channel-supply",
}
