# Webhook duplicate-lead recovery

![Five fictional webhook deliveries become two distinct lead rows in a duplicate lead recovery test.](evidence/cover.png)

A lead intake can receive the same delivery twice after a timeout. The same lead can also arrive under a second delivery ID. This demo replays five deliveries representing two fictional leads. Blind inserts create five destination rows. The SQLite recovery path creates two, with zero duplicate rows.

![Replay comparison showing destination rows and review holds](docs/replay.png)

| Check | Verified result |
| --- | --- |
| Lost response after commit | A worker commits the first lead and exits with no acknowledgement. A new process reading the same database replays the receipt. The row count stays at one. |
| Same lead, different event ID | The receipt records the second event. The original destination row and first-event ID are preserved. |
| Concurrent duplicate | Two simultaneous deliveries add one receipt and one destination row. The second delivery receives the saved result. |
| Review holds | Four inputs are held. They include a reused event ID with a changed payload, a conflicting lead profile, an ambiguous match, and an invalid stage. |
| Full rerun | Replaying the nine deliveries leaves the leads, receipts, and review holds identical. |

## Run it

Use Python 3.10 or newer. Run these commands from the project folder.

~~~sh
python -B demo.py --out demo-output
python -B -m unittest -v
~~~

The command creates a new output directory. Choose another directory for a second demonstration run so the previous databases remain available. The test suite re-creates the scenario twice and checks that the JSON bytes match. The demo itself runs the complete replay against the same SQLite file.

## Five-minute walkthrough

1. Open `example/summary.json`. Compare `comparison.naive` and `comparison.replay_safe`. The two `rows_per_lead` mappings show exactly where the three extra rows came from.
2. Check `lost_response` and `concurrent_duplicate`. Each scenario independently records the before-and-after row counts and the saved receipt behavior.
3. Read `review.rows` to see why each item was held. Check `receipts` and the replay-safe destination rows to verify that the accepted stage and source values stayed attached to the right leads.
4. Run the demo into a new directory and compare its `summary.json` with the saved example. To inspect the destination directly, open `recovery.sqlite` in a SQLite viewer and query `leads`, `receipts`, and `review_holds`. `naive.sqlite` contains the blind-insert comparison rows.

## How the recovery works

The simulator sends JSON-compatible events directly to `recovery.Ledger.receive(event)`. It separates delivery identity from lead identity. An `event_id` identifies one delivery and its saved outcome. A stable `lead_key` identifies the destination row. The stage and source form the lead profile in this exercise. Candidate keys are hints for review. The receiver needs a stable key before it can create a lead.

SQLite starts an immediate transaction before it reads a receipt or checks for a lead. The unique keys, lead insert, and receipt insert share that transaction. Concurrent deliveries use separate connections. After a commit, a retry can read the original outcome even if the first worker exits before it returns. A replay of a successful create still has the outcome `created` and also carries `replayed: true`. A reused event ID with changed data is held. A different event for a known lead with conflicting data is also held. Repeating either input returns its existing hold. The tests inject a receipt failure to check that a lead insert rolls back with it.

The summary schema is versioned under `schema_version`. Its `comparison` section contains SQLite row evidence for both destinations. `lost_response`, `different_event_same_lead`, `concurrent_duplicate`, `review` and `rerun` describe the observed scenarios. The locally generated databases contain fictional IDs, stages, and sources. The hold table keeps reason codes and request digests for repeat detection. Review resolution and live-system integration are outside this offline exercise.

## Inspect the report

Run `python docs/report.py > report.html` in Command Prompt or Bash and open the result locally. The screenshot above is a 1440 × 960 capture of the saved example. The two columns compare the five valid deliveries. Four additional deliveries enter review. The replay check covers all nine.

## Scope

This is an AI-assisted portfolio demonstration with synthetic inputs. It exercises Python and SQLite in one local transaction boundary. A live webhook would also need provider authentication, a stable identity scheme and a recovery strategy for writes to a separate CRM. No network endpoint or vendor account is used.
