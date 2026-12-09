# Succeeded capture extraction

`fitch_succeeded_capture_results.py` reads the Event History JSON arrays. The
**Generate settlement** button runs it in a background thread using the
applied **Settings > History directory**. Pending history writes are flushed
before extraction, and the reader is synchronized with active history writes.
No database queries or Event Hubs sends are made by extraction.

Only records with `outcome="accepted"`, payload `status="succeeded"`, and payload
`event_type` equal to `capture_result` or `capture.response` are included. Failed
send attempts and CLOCK checkpoints are excluded.

Each history date creates `succeeded_capture_results/succeeded_capture_results_YYYY-MM-DD.csv`.
It has two columns, in order:

- `payload`: the entire extracted payload as JSON in a properly quoted CSV cell.
- `expected_settlement_date`: ISO date calculated from `processor_event_time`.

Settlement defaults are one business day, cutoff `23:59:59`, and **Friday and
Saturday** as weekends. After cutoff, one additional business day is added;
exactly at cutoff, none is added. The processor timestamp's date/time and offset
are used as supplied. Public holidays are not modeled.

Examples: Thursday before/at cutoff settles Sunday; Thursday after cutoff
settles Monday. A Friday or Saturday capture before cutoff settles Sunday.

`BatchFilesCreation/succeeded_capture_results_checkpoint.json` records the latest history date read
and whether that date is complete, separately for each input directory. Closed
dates are skipped on subsequent runs. Today's CSV is replaced from the latest
snapshot each run, so refreshing does not append duplicates. On a subsequent
day, the last open date is read once more to capture its final events before it
is marked complete. Actual repeated capture events in history remain repeated
rows; the extractor does not deduplicate business events.

CSV files and checkpoints are replaced atomically, with temporary files beside
each destination. A failed extraction does not advance the checkpoint for the failed
file. Late changes to already completed dates are intentionally not reread.
An empty matching result still produces a CSV header and checkpoints the file.
Future-dated history files are skipped.

After extraction, **Generate settlement** runs `settlement_file_generator.py`
in the same background worker. It reads the CSVs in `succeeded_capture_results/`, looks up
merchant processor accounts in SQL, and writes `settlements/settlement_entries_YYYY-MM-DD.csv`
for each settlement date with new or changed rows. Run the button again to retry
settlement generation if SQL fails after extraction has finished.

The same button extracts accepted `SUCCEEDED` refund updates from `refund_history.json`
into `succeeded_refund_results/succeeded_refund_results.csv`. Each refund has one row
with its payload, the expected settlement date calculated from `data.status_updated_at`
under the capture business-day rule, and the original capture reference. The separate
`succeeded_refund_results_checkpoint.json` tracks the last confirmed journal record
per history directory. A send awaiting confirmation is checked again on the next run.
The checkpoint advances after the CSV has been saved.

Generate settlement groups captures and successful refunds by the `expected_settlement_date`
in their respective CSVs and writes the reports immediately, including future-dated reports.
A new refund for an existing report date updates that report.
Its `original_entry_id` uses the SALE entry ID from earlier settlement files or a sale
being settled in the same run. Matching uses the capture reference within the same
merchant, processor and payment. A missing match leaves the field empty.
**Generate payout** reads the current settlement files and writes payouts and allocations.
**Generate bank statement** reads the current payout files and writes statements.
Refund entries reduce the merchant's net transfer. A negative net produces a signed
payout and a debit on the bank statement once SENT. A zero net produces no transfer.

For each payout date, `payout_allocations/payout_allocations_YYYY-MM-DD.CSV`
links the prior day's posted entries to that day's new payouts by processor,
processor account, merchant, and settlement currency. Each signed entry net is
allocated in full. Weekly payouts receive their allocations when first scheduled.
A subsequent SENT snapshot keeps the same payout ID and adds no allocations.

Each action uploads its new or changed report CSVs to `bronzedl/batchfilesdl` immediately after saving them. The remote
folders are `settlements/`, `payouts/`, `payout_allocations/`, and `bank_statements/`. Corrections
replace the blob under the same name. Existing unchanged files are skipped.
The app uses the account signed in with `az login`. On Windows it also checks
the standard Azure CLI installation directories when the IDE has an older PATH.
Failed uploads are tracked under `.pending-uploads/` and retried by the corresponding action.

Each `SENT` payout is booked on the next calendar day in
`bank_statement/bank_statement_<IBAN>_<date>.CSV`. The generator reads the SQL balance as the
opening balance before the earliest input payout file, using `0.00` when SQL returns `NULL` for a test account's balance. It then applies credits and
debits in date and file-row order. Regeneration reads the SQL balance again.
Use the same opening balance to reproduce the same statements.

From `python_paylens_GUI`, standalone execution uses the default `history`
directory, or accepts an explicit history path:

```powershell
.\.venv\Scripts\python.exe .\BatchFilesCreation\fitch_succeeded_capture_results.py --history-dir "D:\path\to\history"
```

The UI coordinates reads with its history writer. For standalone use, stop the
app's sends or use a stable copy of history to avoid reading during a write.

Run the extraction tests (all fixtures stay in temporary folders here):

```powershell
.\.venv\Scripts\python.exe -m unittest BatchFilesCreation.test_fitch_succeeded_capture_results -v
```
