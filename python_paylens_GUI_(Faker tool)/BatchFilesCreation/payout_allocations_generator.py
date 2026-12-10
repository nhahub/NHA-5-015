"""Link posted settlement entries to the first snapshot of their payout."""
import argparse
import csv
import json
import re
import sys
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from BatchFilesCreation.fitch_succeeded_capture_results import (
    ALLOCATION_DIRECTORY, OUTPUT_DIRECTORY, PAYOUT_DIRECTORY, SETTLEMENT_DIRECTORY,
)
from BatchFilesCreation.payouts_file_generator import CONTRACT_PATH, ONE_DAY, _midnight_utc, _stable_id, write_csv_if_changed


PAYOUT_FILE = re.compile(r'payouts_(\d{4}-\d{2}-\d{2})\.csv', re.IGNORECASE)
SCOPE = ('processor', 'processor_account_id', 'merchant_id')


def _records(path, required):
    with path.open(encoding='utf-8-sig', newline='') as file:
        reader = csv.DictReader(file)
        missing = set(required).difference(reader.fieldnames or ())
        if missing:
            raise ValueError(f'{path.name}: missing columns {", ".join(sorted(missing))}')
        yield from reader


def _scope(row, currency_field):
    return tuple(row[key].strip() for key in (*SCOPE, currency_field))


def _allocations(payout_file, day, settlement_directory, seen_payouts):
    payouts = {}
    for row in _records(payout_file, (*SCOPE, 'currency', 'payout_id', 'payout_amount')):
        payout_id = row['payout_id'].strip()
        if payout_id in seen_payouts:
            continue  # A weekly SENT update carries the original payout ID.
        key = _scope(row, 'currency')
        if not payout_id or not all(key) or key in payouts:
            raise ValueError(f'{payout_file.name}: missing or ambiguous payout for {key}')
        payouts[key] = (payout_id, Decimal(row['payout_amount']))
    seen_payouts.update(payout_id for payout_id, _ in payouts.values())

    settlement_file = settlement_directory / f'settlement_entries_{day - ONE_DAY}.csv'
    if not payouts and not settlement_file.exists():
        return []
    rows = []
    totals = defaultdict(Decimal)
    allocated = set()
    for entry in _records(settlement_file, (*SCOPE, 'settlement_currency', 'entry_id', 'record_status', 'net_amount')):
        if entry['record_status'] != 'POSTED':
            continue
        key = _scope(entry, 'settlement_currency')
        amount = Decimal(entry['net_amount'])
        totals[key] += amount
        if key not in payouts:
            continue  # A merchant whose entries net to zero has no transfer.
        payout_id, _ = payouts[key]
        entry_id = entry['entry_id'].strip()
        allocation_id = _stable_id('allocation', payout_id, entry_id)
        if not entry_id or allocation_id in allocated:
            raise ValueError(f'{settlement_file.name}: missing or duplicate entry ID for payout {payout_id}')
        allocated.add(allocation_id)
        processor, account, merchant, currency = key
        rows.append(dict(allocation_id=allocation_id, processor=processor, processor_account_id=account,
                         payout_id=payout_id, entry_id=entry_id, merchant_id=merchant, currency=currency,
                         allocated_net_amount=format(amount, '.2f'), allocation_source='PROVIDER',
                         created_at=_midnight_utc(day)))

    for key, total in totals.items():
        if total != 0 and key not in payouts:
            raise ValueError(f'{payout_file.name}: missing payout for settlement group {key}')
    for key, (payout_id, expected) in payouts.items():
        if totals.get(key) != expected:
            raise ValueError(f'{settlement_file.name}: entry total for {payout_id} does not match payout amount {expected}')
    return rows


def generate_payout_allocations(payout_directory=PAYOUT_DIRECTORY, *, settlement_directory=SETTLEMENT_DIRECTORY,
                                output_directory=ALLOCATION_DIRECTORY, on_written=None):
    output_directory = Path(output_directory).resolve()
    if not output_directory.is_relative_to(OUTPUT_DIRECTORY):
        raise ValueError('Output directory must be inside BatchFilesCreation')
    output_directory.mkdir(parents=True, exist_ok=True)
    contract = json.loads(CONTRACT_PATH.read_text(encoding='utf-8'))
    columns = [name for name, _ in contract['csv']['payout_allocations_DATE.csv']]
    seen_payouts = set()
    reports = []
    for path in sorted(Path(payout_directory).iterdir(), key=lambda p: p.name.lower()):
        match = PAYOUT_FILE.fullmatch(path.name)
        if not match or not path.is_file():
            continue
        day = date.fromisoformat(match[1])
        rows = _allocations(path, day, Path(settlement_directory), seen_payouts)
        output = output_directory / f'payout_allocations_{day}.CSV'
        if write_csv_if_changed(output, columns, rows):
            if on_written is not None:
                on_written(output)
            reports.append({'path': str(output), 'rows': len(rows)})
    return reports


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--payout-dir', type=Path, default=PAYOUT_DIRECTORY)
    parser.add_argument('--settlement-dir', type=Path, default=SETTLEMENT_DIRECTORY)
    args = parser.parse_args()
    print(json.dumps(generate_payout_allocations(args.payout_dir, settlement_directory=args.settlement_dir), indent=2))
