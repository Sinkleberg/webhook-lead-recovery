"""Build a reproducible, offline comparison for fictional lead deliveries."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Barrier

from recovery import Ledger


FIRST = {"event_id": "EVT-001", "lead_key": "LEAD-001", "stage": "new", "source": "form"}
SAME_LEAD = {**FIRST, "event_id": "EVT-002"}
CONCURRENT = {"event_id": "EVT-003", "lead_key": "LEAD-002", "stage": "new", "source": "import"}
REVIEW = [
    {**FIRST, "stage": "qualified"},
    {**CONCURRENT, "event_id": "EVT-004", "stage": "qualified"},
    {"event_id": "EVT-005", "possible_lead_keys": ["LEAD-001", "LEAD-002"], "stage": "new", "source": "form"},
    {"event_id": "EVT-006", "lead_key": "LEAD-003", "stage": "unknown", "source": "form"},
]
LOST_RESPONSE_EXIT = 75


def naive_rows(path: Path, deliveries: list[dict]) -> list[dict]:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.row_factory = sqlite3.Row
        connection.execute(
            """
            CREATE TABLE leads (
                row_id INTEGER PRIMARY KEY, lead_key TEXT NOT NULL, event_id TEXT NOT NULL,
                stage TEXT NOT NULL, source TEXT NOT NULL
            )
            """
        )
        connection.executemany(
            "INSERT INTO leads (lead_key, event_id, stage, source) VALUES (?, ?, ?, ?)",
            [(row["lead_key"], row["event_id"], row["stage"], row["source"]) for row in deliveries],
        )
        return [dict(row) for row in connection.execute("SELECT * FROM leads ORDER BY row_id")]


def row_counts(rows: list[dict]) -> dict:
    counts = Counter(row["lead_key"] for row in rows)
    return {
        "destination_rows": len(rows),
        "distinct_leads": len(counts),
        "duplicate_rows": len(rows) - len(counts),
        "rows_per_lead": dict(sorted(counts.items())),
        "rows": rows,
    }


def run_demo(output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=False)
    db = output / "recovery.sqlite"
    child = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).resolve()), "--drop-response", str(db)],
        capture_output=True,
        timeout=20,
    )
    if child.returncode != LOST_RESPONSE_EXIT or child.stdout or child.stderr:
        raise RuntimeError("Expected the first worker to commit and exit without a response")

    # The first worker exited. This Ledger opens a new SQLite connection on each call.
    ledger = Ledger(db)
    before_retry = ledger.snapshot()
    retry = ledger.receive(FIRST)
    after_retry = ledger.snapshot()
    if before_retry != after_retry or len(before_retry["leads"]) != 1 or not retry.replayed:
        raise RuntimeError("Recovery did not find exactly one previously committed lead")

    same_lead = ledger.receive(SAME_LEAD)
    before_race = ledger.snapshot()
    gate = Barrier(2, timeout=10)

    def deliver_in_parallel():
        gate.wait()
        return ledger.receive(CONCURRENT)

    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = [workers.submit(deliver_in_parallel) for _ in range(2)]
        concurrent = [future.result(timeout=15) for future in futures]

    after_race = ledger.snapshot()
    held = [ledger.receive(event) for event in REVIEW]
    before_rerun = ledger.snapshot()

    valid = [FIRST, FIRST, SAME_LEAD, CONCURRENT, CONCURRENT]
    rerun = [ledger.receive(event) for event in valid + REVIEW]
    current = ledger.snapshot()
    if current != before_rerun or not all(result.replayed for result in rerun):
        raise RuntimeError("Repeating the original deliveries changed persistent state")

    naive = row_counts(naive_rows(output / "naive.sqlite", valid))
    safe = row_counts(current["leads"])
    race_receipts = len(after_race["receipts"]) - len(before_race["receipts"])
    race_leads = len(after_race["leads"]) - len(before_race["leads"])
    hold_reasons = Counter(row["reason"] for row in current["review_holds"])
    if (
        naive["destination_rows"] != 5 or safe["destination_rows"] != 2
        or race_receipts != 1 or race_leads != 1 or sum(result.replayed for result in concurrent) != 1
        or same_lead.outcome != "already_exists" or len(held) != len(hold_reasons) or len(held) != 4
    ):
        raise RuntimeError("The fixture's reconciliation checks failed")

    result = {
        "schema_version": 1,
        "passed": True,
        "comparison": {"naive": naive, "replay_safe": safe},
        "lost_response": {
            "worker_exit": child.returncode,
            "rows_before_retry": len(before_retry["leads"]),
            "rows_after_retry": len(after_retry["leads"]),
            "retry": asdict(retry),
        },
        "different_event_same_lead": asdict(same_lead),
        "concurrent_duplicate": {
            "deliveries": len(concurrent),
            "replayed": sum(result.replayed for result in concurrent),
            "receipt_rows_added": race_receipts,
            "destination_rows_added": race_leads,
        },
        "review": {
            "total": len(current["review_holds"]),
            "by_reason": dict(sorted(hold_reasons.items())),
            "rows": current["review_holds"],
        },
        "rerun": {"deliveries": len(rerun), "replayed": sum(result.replayed for result in rerun), "state_unchanged": True},
        "receipts": current["receipts"],
    }
    with (output / "summary.json").open("x", encoding="utf-8", newline="\n") as summary:
        json.dump(result, summary, indent=2, sort_keys=True)
        summary.write("\n")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    options = parser.add_mutually_exclusive_group(required=True)
    options.add_argument("--out", type=Path, help="New directory for the two SQLite files and summary.json")
    options.add_argument("--drop-response", type=Path, help=argparse.SUPPRESS)
    flags = parser.parse_args()

    if flags.drop_response is not None:
        info = Ledger(flags.drop_response).receive(FIRST)
        if info.outcome != "created" or info.replayed:
            return 1
        # The transaction is closed before the worker exits. No acknowledgement is emitted.
        os._exit(LOST_RESPONSE_EXIT)

    try:
        run_demo(flags.out)
    except FileExistsError:
        parser.error(f"Output directory already exists: {flags.out}")
    print(flags.out / "summary.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

