# Succeeded capture extraction

`fitch_succeeded_capture_results.py` reads the Event History JSON arrays. The
**Generate selected files** button runs it in a background thread using the
applied **Settings > History directory**. Pending history writes are flushed
before extraction, and the reader is synchronized with active history writes.
No database queries or Event Hubs sends are made by extraction.

Only records with `outcome="accepted"`, payload `status="succeeded"`, and payload
`event_type` equal to `capture_result` or `capture.response` are included. Failed
send attempts and CLOCK checkpoints are excluded.

Each history date creates `succeeded_capture_results_YYYY-MM-DD.csv` in this
folder. It has two columns, in order:

- `payload`: the entire extracted payload as JSON in a properly quoted CSV cell.
- `expected_settlement_date`: ISO date calculated from `processor_event_time`.

Settlement defaults are one business day, cutoff `23:59:59`, and **Friday and
Saturday** as weekends. After cutoff, one additional business day is added;
exactly at cutoff, none is added. The processor timestamp's date/time and offset
are used as supplied. Public holidays are not modeled.

Examples: Thursday before/at cutoff settles Sunday; Thursday after cutoff
settles Monday. A Friday or Saturday capture before cutoff settles Sunday.

`succeeded_capture_results_checkpoint.json` records the latest history date read
and whether that date is complete, separately for each input directory. Closed
dates are skipped on subsequent runs. Today's CSV is replaced from the latest
snapshot each run, so refreshing does not append duplicates. On a subsequent
day, the last open date is read once more to capture its final events before it
is marked complete. Actual repeated capture events in history remain repeated
rows; the extractor does not deduplicate business events.

CSV files and checkpoints are replaced atomically, with temporary files in this
folder. A failed extraction does not advance the checkpoint for the failed
file. Late changes to already completed dates are intentionally not reread.
An empty matching result still produces a CSV header and checkpoints the file.
Future-dated history files are skipped.

After extraction, **Generate selected files** runs `settlement_file_generator.py`
in the same background worker. It reads the capture CSVs in this folder, looks up
merchant processor accounts in SQL, and writes `settlement_entries_YYYY-MM-DD.csv`
for each settlement date with new or changed rows. Run the button again to retry
settlement generation if SQL fails after extraction has finished. The five
dataset tables are previews. Both generated CSV types are saved in this folder.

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
