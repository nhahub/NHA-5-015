"""Extract newly confirmed refunds from the versioned refund journal."""
import csv
import json
from pathlib import Path
from threading import Lock

from BatchFilesCreation.fitch_succeeded_capture_results import (
    DEFAULT_HISTORY_DIRECTORY, OUTPUT_DIRECTORY, _atomic_write, expected_settlement_date,
)
from Transactions_tests.refund_history import read_refunds


REFUND_DIRECTORY = OUTPUT_DIRECTORY / 'succeeded_refund_results'
REFUND_CSV = 'succeeded_refund_results.csv'
CHECKPOINT = 'succeeded_refund_results_checkpoint.json'
COLUMNS = ('payload', 'expected_settlement_date', 'capture_reference')
_LOCK = Lock()


def extract_succeeded_refund_results(history_directory=DEFAULT_HISTORY_DIRECTORY, *, output_directory=REFUND_DIRECTORY):
    source = str(Path(history_directory).expanduser().resolve())
    directory = Path(output_directory).expanduser().resolve()
    if not directory.is_relative_to(OUTPUT_DIRECTORY):
        raise ValueError('Output directory must be inside BatchFilesCreation')
    path = directory / REFUND_CSV
    checkpoint = (OUTPUT_DIRECTORY if directory == REFUND_DIRECTORY else directory) / CHECKPOINT
    with _LOCK:
        directory.mkdir(parents=True, exist_ok=True)
        sources = {}
        if path.exists() and checkpoint.exists():
            sources = json.loads(checkpoint.read_text(encoding='utf-8'))['sources']
        previous = sources.get(source, {})
        records = read_refunds(source)
        start = previous.get('confirmed_records', 0)
        if start and (start > len(records) or records[start - 1]['payload']['event_id'] != previous['last_event_id']):
            start = 0
        end = start
        additions = {}
        for record in records[start:]:
            # A send retry acknowledges this same journal row in place.
            if record['outcome'] != 'accepted':
                break
            payload = record['payload']
            data = payload['data']
            if data['status'] == 'SUCCEEDED' and payload['refund_version'] >= 2:
                additions[data['refund_id']] = {
                    'payload': json.dumps(payload, ensure_ascii=False),
                    'expected_settlement_date': expected_settlement_date(data['status_updated_at']),
                    'capture_reference': (record.get('processor_capture_reference')
                                          or data.get('processor_capture_reference') or data.get('capture_reference') or ''),
                }
            end += 1

        files = []
        if additions and path.exists():
            with path.open(encoding='utf-8', newline='') as file:
                existing = list(csv.DictReader(file))
            for row in existing:
                additions.pop(json.loads(row['payload'])['data']['refund_id'], None)
        else:
            existing = []
        if additions or not path.exists():
            def write(file):
                writer = csv.DictWriter(file, fieldnames=COLUMNS)
                writer.writeheader()
                writer.writerows(existing)
                writer.writerows(additions.values())
            _atomic_write(path, write)
            files.append(str(path))
        if end:
            position = dict(confirmed_records=end, last_event_id=records[end - 1]['payload']['event_id'])
            if position != previous:
                sources[source] = position
                _atomic_write(checkpoint, lambda file: json.dump({'sources': sources}, file, indent=2))
        return {'files': files, 'rows': len(additions), 'checkpoint': str(checkpoint)}
