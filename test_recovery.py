"""Offline tests for the synthetic SQLite destination and its demo evidence."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from demo import CONCURRENT, FIRST, SAME_LEAD, run_demo
from recovery import Ledger


HERE = Path(__file__).resolve().parent


class LeadRecoveryTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory(prefix="test-recovery-", dir=HERE)
        self.addCleanup(scratch.cleanup)
        self.directory = Path(scratch.name)
        self.database = self.directory / "ledger.sqlite"
        self.ledger = Ledger(self.database)

    def test_one_event_can_replay_after_a_new_ledger_opens_the_same_file(self):
        original = self.ledger.receive(FIRST)
        reordered = dict(reversed(list(FIRST.items())))
        replay = Ledger(self.database).receive(reordered)
        self.assertEqual((original.outcome, original.replayed), ("created", False))
        self.assertEqual((replay.outcome, replay.replayed), ("created", True))
        self.assertEqual(len(self.ledger.snapshot()["leads"]), 1)

    def test_same_lead_with_a_new_event_id_does_not_create_a_new_row(self):
        self.ledger.receive(FIRST)
        alias = self.ledger.receive(SAME_LEAD)
        self.assertEqual((alias.outcome, alias.replayed), ("already_exists", False))
        state = self.ledger.snapshot()
        self.assertEqual([row["first_event_id"] for row in state["leads"]], ["EVT-001"])
        self.assertEqual([receipt["event_id"] for receipt in state["receipts"]], ["EVT-001", "EVT-002"])

    def test_simultaneous_repeat_and_alias_events_produce_one_lead(self):
        deliveries = [FIRST, SAME_LEAD, FIRST, SAME_LEAD, FIRST, SAME_LEAD]
        gate = Barrier(len(deliveries), timeout=10)

        def deliver(payload):
            gate.wait()
            return self.ledger.receive(payload)

        with ThreadPoolExecutor(max_workers=len(deliveries)) as workers:
            results = list(workers.map(deliver, deliveries))
        self.assertEqual(sum(result.outcome == "created" and not result.replayed for result in results), 1)
        self.assertEqual(sum(result.replayed for result in results), 4)
        state = self.ledger.snapshot()
        self.assertEqual(len(state["leads"]), 1)
        self.assertEqual(len(state["receipts"]), 2)
        self.assertEqual(state["review_holds"], [])

    def test_event_id_conflict_preserves_first_result_and_holds_changed_payload(self):
        self.ledger.receive(FIRST)
        collision = {**FIRST, "lead_key": "LEAD-002"}
        held = self.ledger.receive(collision)
        self.assertEqual((held.outcome, held.reason), ("held_conflict", "event_id_reused"))
        self.assertTrue(self.ledger.receive(collision).replayed)
        self.assertTrue(self.ledger.receive(FIRST).replayed)
        state = self.ledger.snapshot()
        self.assertEqual([row["lead_key"] for row in state["leads"]], ["LEAD-001"])
        self.assertEqual([row["outcome"] for row in state["receipts"]], ["created"])
        self.assertEqual(len(state["review_holds"]), 1)

    def test_profile_conflict_keeps_existing_values(self):
        self.ledger.receive(CONCURRENT)
        attempt = {**CONCURRENT, "event_id": "EVT-004", "stage": "qualified"}
        result = self.ledger.receive(attempt)
        self.assertEqual((result.outcome, result.reason), ("held_conflict", "lead_profile_conflict"))
        self.assertTrue(self.ledger.receive(attempt).replayed)
        state = self.ledger.snapshot()
        self.assertEqual([row["stage"] for row in state["leads"]], ["new"])
        self.assertEqual(len(state["review_holds"]), 1)

    def test_ambiguous_hints_and_invalid_events_hold_without_creating_leads(self):
        ambiguous = {"event_id": "EVT-005", "possible_lead_keys": ["LEAD-001", "LEAD-002"]}
        one_hint = {"event_id": "EVT-006", "possible_lead_keys": ["LEAD-001"]}
        malformed = {**FIRST, "event_id": "bad-id"}
        wrong_stage = {**FIRST, "stage": ["new"]}
        unexpected = {**SAME_LEAD, "extra": "fictional"}
        for payload, outcome, reason in [
            (ambiguous, "held_ambiguous", "ambiguous_lead"),
            (one_hint, "held_ambiguous", "ambiguous_lead"),
            (malformed, "held_invalid", "invalid_event_id"),
            (wrong_stage, "held_invalid", "invalid_stage"),
            (unexpected, "held_invalid", "unexpected_fields"),
        ]:
            with self.subTest(payload=payload):
                result = self.ledger.receive(payload)
                self.assertEqual((result.outcome, result.reason, result.replayed), (outcome, reason, False))
                self.assertTrue(self.ledger.receive(payload).replayed)
        state = self.ledger.snapshot()
        self.assertEqual(state["leads"], [])
        self.assertEqual(len(state["review_holds"]), 5)
        self.assertEqual(len(state["receipts"]), 4)

    def test_failed_receipt_insert_rolls_back_lead_insert(self):
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute(
                """
                CREATE TRIGGER test_abort_receipt BEFORE INSERT ON receipts
                BEGIN
                    SELECT RAISE(ABORT, 'injected receipt failure');
                END
                """
            )
        with self.assertRaisesRegex(sqlite3.IntegrityError, "injected receipt failure"):
            self.ledger.receive(FIRST)
        self.assertEqual(self.ledger.snapshot(), {"leads": [], "receipts": [], "review_holds": []})

        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute("DROP TRIGGER test_abort_receipt")
        self.assertEqual(self.ledger.receive(FIRST).outcome, "created")
        self.assertEqual(len(self.ledger.snapshot()["leads"]), 1)

    def test_demo_summary_is_repeatable_and_matches_the_saved_sqlite_rows(self):
        first_output = self.directory / "demo-one"
        second_output = self.directory / "demo-two"
        summary = run_demo(first_output)
        self.assertEqual(summary, run_demo(second_output))
        first_json = (first_output / "summary.json").read_bytes()
        self.assertEqual(first_json, (second_output / "summary.json").read_bytes())
        self.assertEqual(json.loads(first_json), summary)

        for result_key, file in [("naive", "naive.sqlite"), ("replay_safe", "recovery.sqlite")]:
            with closing(sqlite3.connect(first_output / file)) as connection:
                counts = dict(connection.execute("SELECT lead_key, COUNT(*) FROM leads GROUP BY lead_key"))
                self.assertEqual(summary["comparison"][result_key]["rows_per_lead"], counts)
        self.assertEqual(summary["lost_response"]["rows_before_retry"], 1)
        self.assertEqual(summary["lost_response"]["rows_before_retry"], summary["lost_response"]["rows_after_retry"])
        self.assertTrue(summary["lost_response"]["retry"]["replayed"])
        self.assertTrue(summary["rerun"]["state_unchanged"])
        self.assertEqual(summary["rerun"]["replayed"], 9)
        with self.assertRaises(FileExistsError):
            run_demo(first_output)
        self.assertEqual(first_json, (first_output / "summary.json").read_bytes())

