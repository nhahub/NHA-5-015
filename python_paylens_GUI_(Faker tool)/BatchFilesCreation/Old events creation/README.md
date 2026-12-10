# Historical events for August through November 2026

From `python_paylens_GUI`, run

```powershell
.\.venv\Scripts\python.exe ".\BatchFilesCreation\Old events creation\main.py"
```

The script uses the GUI's SQL and Event Hubs settings. It publishes to `transactionevents` as fast as the service acknowledges messages. The two-hour spacing is in the historical event timestamps. Azure assigns its own enqueue time at delivery.

Each of the 122 days has six slots. Across the whole period there are 702 ordinary five-event payments, one run of each of the 15 selected workbook exceptions, and 15 refund-only slots. Each refund refers to a distinct earlier ordinary capture and sends two versions. The responses comprise 13 successes, one failure, and one pending funds. Merchant 1 has a 60% selection probability and online channels have a 75% probability. The exception payloads retain the workbook's deliberate validation failures.

The local `backfill.sqlite3` stores the generated payloads and send progress. Run the same command after an interruption to resume. If a send reaches the hub but its acknowledgement fails to reach the script, the retry uses the same event ID. A completed run can regenerate the local reports without resending acknowledged events.

The script writes `settlements/`, `payouts/`, `payout_allocations/` and `bank_statement/` beside `main.py`. It uses the GUI settlement calendar and links each successful refund to its original sale. The reports can extend into December for November activity. Blob upload is manual.
