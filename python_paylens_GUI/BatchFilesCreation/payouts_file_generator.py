"""Generate dated payout snapshots from settlement CSVs and SQL accounts."""

import argparse
import csv
import json
import re
import sys
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from BatchFilesCreation.fitch_succeeded_capture_results import (
    OUTPUT_DIRECTORY, PAYOUT_DIRECTORY, SETTLEMENT_DIRECTORY, _atomic_write,
)
from utils.Sql_interface import create_sql_connection


CONTRACT_PATH = OUTPUT_DIRECTORY.parent / 'paylens_ui' / 'contracts.json'
SETTLEMENT_FILENAME = re.compile(r'settlement_entries_(\d{4}-\d{2}-\d{2})\.csv', re.IGNORECASE)
REQUIRED_COLUMNS = {'merchant_id', 'processor', 'processor_account_id',
                    'settlement_currency', 'record_status', 'net_amount'}
ONE_DAY = timedelta(days=1)
ONE_WEEK = timedelta(days=7)


@dataclass
class MerchantTotal:
    processor: str
    processor_account_id: str
    currency: str
    amount: Decimal = Decimal('0.00')

    @property
    def scope(self):
        return self.processor, self.processor_account_id, self.currency


def _read_settlement(path):
    totals = {}
    with path.open(encoding='utf-8-sig', newline='') as file:
        reader = csv.DictReader(file)
        missing = REQUIRED_COLUMNS - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f'{path.name}: missing columns {", ".join(sorted(missing))}')
        for row in reader:
            if row['record_status'] != 'POSTED':
                continue
            merchant_id = (row['merchant_id'] or '').strip()
            scope = tuple((row[key] or '').strip() for key in
                          ('processor', 'processor_account_id', 'settlement_currency'))
            location = f'{path.name}, line {reader.line_num}'
            if not merchant_id or not all(scope):
                raise ValueError(f'{location}: incomplete merchant, processor account, or currency')
            try:
                amount = Decimal(row['net_amount'] or '')
            except InvalidOperation as exc:
                raise ValueError(f'{location}: invalid net_amount') from exc
            if not amount.is_finite():
                raise ValueError(f'{location}: invalid net_amount')
            if merchant_id not in totals:
                totals[merchant_id] = MerchantTotal(*scope)
            total = totals[merchant_id]
            if total.scope != scope:
                raise ValueError(f'{location}: merchant {merchant_id} has mixed processor accounts or currencies')
            total.amount += amount
    return {merchant_id: total for merchant_id, total in totals.items() if total.amount != 0}


def _load_payout_settings(account_keys):
    if not account_keys:
        return {}, {}
    cursor = create_sql_connection()
    with closing(cursor.connection), closing(cursor):
        beneficiaries = {}
        for merchant_id in sorted({key[0] for key in account_keys}):
            cursor.execute('SELECT TOP (2) iban FROM dbo.merchant_payout_accounts '
                           'WHERE merchant_id = ? AND is_default = 1', merchant_id)
            matches = cursor.fetchall()
            if len(matches) != 1 or not matches[0][0]:
                raise ValueError(f'Merchant {merchant_id} must have one default payout account with an IBAN')
            beneficiaries[merchant_id] = str(matches[0][0]).strip()

        frequencies = {}
        for key in sorted(account_keys):
            merchant_id, processor, account_id = key
            cursor.execute('SELECT TOP (2) payout_frequency FROM dbo.merchant_processor_accounts '
                           'WHERE merchant_id = ? AND processor = ? AND processor_account_id = ?',
                           merchant_id, processor, account_id)
            matches = cursor.fetchall()
            if len(matches) != 1:
                raise ValueError(f'Expected one processor account for merchant {merchant_id}, '
                                 f'processor {processor}, account {account_id}')
            frequency = str(matches[0][0]).strip().lower()
            if frequency not in {'daily', 'weekly'}:
                raise ValueError(f'Unsupported payout frequency for merchant {merchant_id}: {frequency!r}')
            frequencies[key] = frequency
    return beneficiaries, frequencies


def _stable_id(kind, *parts):
    key = json.dumps(['paylens', kind, *parts], separators=(',', ':'))
    return f'{kind}_{uuid5(NAMESPACE_URL, key)}'


def _midnight_utc(day):
    return f'{day.isoformat()}T00:00:00Z'


def _snapshot(payout, report_day, dispatch_day, status):
    sent = status == 'SENT'
    return dict(
        payout,
        report_id=_stable_id('payout_report', report_day.isoformat()),
        status=status,
        scheduled_at='' if sent else _midnight_utc(dispatch_day),
        sent_at=_midnight_utc(dispatch_day) if sent else '',
        expected_arrival_date=(dispatch_day + ONE_DAY).isoformat(),
        bank_transfer_reference=_stable_id('transfer', payout['payout_id']) if sent else '',
        updated_at=_midnight_utc(report_day),
        failure_code='',
    )


def write_csv_if_changed(path, columns, rows):
    if path.exists():
        with path.open(encoding='utf-8-sig', newline='') as file:
            previous = csv.DictReader(file)
            if previous.fieldnames == columns and list(previous) == rows:
                return False

    def write(file):
        writer = csv.DictWriter(file, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)

    _atomic_write(path, write)
    return True


def generate_payout_files(settlement_directory=SETTLEMENT_DIRECTORY, *,
                          output_directory=PAYOUT_DIRECTORY, as_of=None, on_written=None):
    """Write initial payouts and weekly SENT snapshots due as of the given date."""
    settlement_directory = Path(settlement_directory).expanduser().resolve()
    output_directory = Path(output_directory).expanduser().resolve()
    if not settlement_directory.is_dir():
        raise FileNotFoundError(f'Settlement directory does not exist: {settlement_directory}')
    if not output_directory.is_relative_to(OUTPUT_DIRECTORY):
        raise ValueError('Output directory must be inside BatchFilesCreation')
    as_of = date.today() if as_of is None else as_of

    settlements = {}
    for path in sorted(settlement_directory.iterdir()):
        match = SETTLEMENT_FILENAME.fullmatch(path.name)
        if match and path.is_file():
            day = date.fromisoformat(match[1])
            if day in settlements:
                raise ValueError(f'Multiple settlement files for {day.isoformat()}')
            settlements[day] = _read_settlement(path)
    output_directory.mkdir(parents=True, exist_ok=True)
    if not settlements:
        return []

    account_keys = {(merchant_id, total.processor, total.processor_account_id)
                    for totals in settlements.values() for merchant_id, total in totals.items()}
    beneficiaries, frequencies = _load_payout_settings(account_keys)
    reports = defaultdict(list)
    for settlement_day, totals in sorted(settlements.items()):
        initial_day = settlement_day + ONE_DAY
        initial_rows = reports[initial_day]
        # A correction can remove the last movement from an existing weekly snapshot.
        weekly_day = settlement_day + ONE_WEEK
        if weekly_day <= as_of and (output_directory / f'payouts_{weekly_day}.CSV').exists():
            reports.setdefault(weekly_day, [])
        for merchant_id, total in sorted(totals.items()):
            payout = dict(
                payout_id=_stable_id('payout', settlement_day.isoformat(), merchant_id),
                merchant_id=merchant_id,
                processor=total.processor,
                processor_account_id=total.processor_account_id,
                beneficiary_account_id=beneficiaries[merchant_id],
                currency=total.currency,
                payout_amount=format(total.amount, '.2f'),
            )
            if frequencies[merchant_id, total.processor, total.processor_account_id] == 'daily':
                initial_rows.append(_snapshot(payout, initial_day, initial_day, 'SENT'))
            else:
                initial_rows.append(_snapshot(payout, initial_day, weekly_day, 'SCHEDULED'))
                if weekly_day <= as_of:
                    reports[weekly_day].append(_snapshot(payout, weekly_day, weekly_day, 'SENT'))

    contract = json.loads(CONTRACT_PATH.read_text(encoding='utf-8'))
    columns = [name for name, _ in contract['csv']['payouts_DATE.csv']]
    generated = []
    for report_day, rows in sorted(reports.items()):
        path = output_directory / f'payouts_{report_day.isoformat()}.CSV'
        if not write_csv_if_changed(path, columns, rows):
            continue
        if on_written is not None:
            on_written(path)
        generated.append({'path': str(path), 'rows': len(rows)})
    return generated


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--settlement-dir', type=Path, default=SETTLEMENT_DIRECTORY,
                        help='Directory containing settlement_entries_YYYY-MM-DD.csv')
    parser.add_argument('--as-of', type=date.fromisoformat,
                        help='Generate weekly SENT snapshots due through this date (default: today)')
    args = parser.parse_args()
    print(json.dumps(generate_payout_files(args.settlement_dir, as_of=args.as_of), indent=2))
