# Succeeded capture extraction

`fitch_succeeded_capture_results.py` reads the Event History JSON arrays. The
**Generate files** button runs it in a background thread using the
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

After extraction, **Generate files** runs `settlement_file_generator.py`
in the same background worker. It reads the CSVs in `succeeded_capture_results/`, looks up
merchant processor accounts in SQL, and writes `settlements/settlement_entries_YYYY-MM-DD.csv`
for each settlement date with new or changed rows. Run the button again to retry
settlement generation if SQL fails after extraction has finished. The worker then runs `payouts_file_generator.py`
and `bank_statement_generator.py` in order. Payout generation reads `settlements/`
and writes `payouts/payouts_YYYY-MM-DD.CSV`. Bank statement generation reads `payouts/`.

**Generate files** also uploads each new or changed settlement, payout, and bank
statement CSV to `bronzedl/batchfilesdl` immediately after saving it. The remote
folders are `settlements/`, `payouts/`, and `bank_statements/`. Corrections
replace the blob under the same name. Existing unchanged files are skipped.
The app uses the account signed in with `az login`. On Windows it also checks
the standard Azure CLI installation directories when the IDE has an older PATH.
Failed uploads are tracked under `.pending-uploads/` for the next button run.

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
