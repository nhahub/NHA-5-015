"""Extract sent, succeeded captures from daily history into two-column CSVs."""
import argparse
import csv
import json
import os
import re
from datetime import date, datetime, time, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock


OUTPUT_DIRECTORY = Path(__file__).resolve().parent
CAPTURE_DIRECTORY = OUTPUT_DIRECTORY / 'succeeded_capture_results'
SETTLEMENT_DIRECTORY = OUTPUT_DIRECTORY / 'settlements'
PAYOUT_DIRECTORY = OUTPUT_DIRECTORY / 'payouts'
ALLOCATION_DIRECTORY = OUTPUT_DIRECTORY / 'payout_allocations'
BANK_STATEMENT_DIRECTORY = OUTPUT_DIRECTORY / 'bank_statement'
DEFAULT_HISTORY_DIRECTORY = OUTPUT_DIRECTORY.parent / 'history'
CHECKPOINT_NAME = 'succeeded_capture_results_checkpoint.json'
HISTORY_NAME = re.compile(r'event_history_(\d{4}-\d{2}-\d{2})\.json\Z')
CAPTURE_RESULT_TYPES = {'capture_result', 'capture.response'}
_GENERATION_LOCK = Lock()


def expected_settlement_date(processor_event_time, *, settlement_delay_days=1,
                             settlement_cutoff_time=time(23, 59, 59),
                             settlement_basis_calculation='business',
                             weekend_days=(4, 5)):
    """Keep the processor timestamp's date/offset; Friday/Saturday are weekends."""
    if settlement_basis_calculation != 'business':
        raise ValueError('settlement_basis_calculation must be business')
    if not isinstance(settlement_delay_days, int) or settlement_delay_days < 0:
        raise ValueError('settlement_delay_days must be a nonnegative integer')
    weekend_days = frozenset(weekend_days)
    if not weekend_days <= set(range(7)) or len(weekend_days) == 7:
        raise ValueError('weekend_days must leave at least one working day')
    stamp = datetime.fromisoformat(processor_event_time.replace('Z', '+00:00'))
    remaining = settlement_delay_days + (stamp.time() > settlement_cutoff_time)
    result = stamp.date()
    while remaining:
        result += timedelta(days=1)
        if result.weekday() not in weekend_days:
            remaining -= 1
    while result.weekday() in weekend_days:
        result += timedelta(days=1)
    return result.isoformat()


def _atomic_write(path, write):
    """Replace only a fully written file; all temporary files stay beside it."""
    temporary = None
    try:
        with NamedTemporaryFile(mode='w', encoding='utf-8', newline='',
                                dir=path.parent, suffix='.tmp', delete=False) as file:
            temporary = Path(file.name)
            write(file)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _write_captures(history_file, output_file):
    records = json.loads(history_file.read_text(encoding='utf-8'))
    if not isinstance(records, list):
        raise ValueError(f'{history_file.name}: expected a JSON array')
    count = 0

    def write(file):
        nonlocal count
        writer = csv.writer(file)
        writer.writerow(['payload', 'expected_settlement_date'])
        for index, record in enumerate(records, start=1):
            if not isinstance(record, dict):
                raise ValueError(f'{history_file.name}: record {index} must be an object')
            payload = record.get('payload')
            if (record.get('outcome') != 'accepted' or not isinstance(payload, dict)
                    or payload.get('event_type') not in CAPTURE_RESULT_TYPES
                    or payload.get('status') != 'succeeded'):
                continue
            try:
                settlement = expected_settlement_date(payload['processor_event_time'])
            except (KeyError, TypeError, AttributeError, ValueError) as exc:
                raise ValueError(f'{history_file.name}: invalid processor_event_time '
                                 f'in record {index}: {exc}') from exc
            writer.writerow([json.dumps(payload, ensure_ascii=False), settlement])
            count += 1

    _atomic_write(output_file, write)
    return count


def extract_succeeded_capture_results(history_directory=DEFAULT_HISTORY_DIRECTORY, *,
                                      output_directory=CAPTURE_DIRECTORY, today=None):
    """Checkpoint closed days, refreshing today's CSV until its final next-day read.

    Each history date has one CSV. Refresh replaces its CSV rather than appending
    duplicate rows. A checkpoint advances only after CSV creation succeeds.
    """
    history_directory = Path(history_directory).expanduser().resolve()
    output_directory = Path(output_directory).expanduser().resolve()
    # Even callers/tests must keep generated artifacts inside BatchFilesCreation.
    if not output_directory.is_relative_to(OUTPUT_DIRECTORY):
        raise ValueError('Output directory must be inside BatchFilesCreation')
    if not history_directory.is_dir():
        raise FileNotFoundError(f'History directory does not exist: {history_directory}')
    today = today or date.today()
    with _GENERATION_LOCK:
        output_directory.mkdir(parents=True, exist_ok=True)
        checkpoint_directory = OUTPUT_DIRECTORY if output_directory == CAPTURE_DIRECTORY else output_directory
        checkpoint_file = checkpoint_directory / CHECKPOINT_NAME
        checkpoint = json.loads(checkpoint_file.read_text(encoding='utf-8')) if checkpoint_file.exists() else {'sources': {}}
        source_key = str(history_directory)
        previous = checkpoint['sources'].get(source_key, {})
        last_date = date.fromisoformat(previous['last_file_date']) if previous else None
        histories = []
        for path in history_directory.glob('event_history_*.json'):
            match = HISTORY_NAME.fullmatch(path.name)
            if match:
                file_date = date.fromisoformat(match[1])
                if file_date <= today and (last_date is None or file_date > last_date
                        or (file_date == last_date and not previous['complete'])):
                    histories.append((file_date, path))
        outputs = []
        rows = 0
        for file_date, history_file in sorted(histories):
            output_file = output_directory / f'succeeded_capture_results_{file_date.isoformat()}.csv'
            rows += _write_captures(history_file, output_file)
            checkpoint['sources'][source_key] = {
                'last_file_date': file_date.isoformat(), 'complete': file_date < today,
            }
            _atomic_write(checkpoint_file, lambda file: json.dump(checkpoint, file, indent=2))
            outputs.append(str(output_file))
        return {'files': outputs, 'rows': rows, 'checkpoint': str(checkpoint_file)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--history-dir', type=Path, default=DEFAULT_HISTORY_DIRECTORY)
    args = parser.parse_args()
    print(json.dumps(extract_succeeded_capture_results(args.history_dir), indent=2))
