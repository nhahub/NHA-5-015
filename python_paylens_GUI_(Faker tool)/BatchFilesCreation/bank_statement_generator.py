"""Generate next-day account statements from SENT payouts and SQL opening balances."""

import argparse
import csv
import json
import re
import sys
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from BatchFilesCreation.fitch_succeeded_capture_results import (
    BANK_STATEMENT_DIRECTORY, OUTPUT_DIRECTORY, PAYOUT_DIRECTORY,
)
from BatchFilesCreation.payouts_file_generator import CONTRACT_PATH, _stable_id, write_csv_if_changed
from utils.Sql_interface import create_sql_connection


PAYOUT_FILENAME = re.compile(r'payouts_(\d{4}-\d{2}-\d{2}|\d{1,2}-\d{1,2}-\d{4})\.csv', re.I)
REQUIRED_COLUMNS = {'merchant_id', 'beneficiary_account_id', 'payout_id', 'status',
                    'currency', 'bank_transfer_reference'}


def _money(value, location):
    try:
        amount = Decimal(str(value))
        if amount.is_finite() and amount == amount.quantize(Decimal('0.01')):
            return amount
    except InvalidOperation:
        pass
    raise ValueError(f'{location}: expected an amount in whole cents')


def _read_payouts(path):
    by_account = defaultdict(list)
    with path.open(encoding='utf-8-sig', newline='') as file:
        reader = csv.DictReader(file)
        columns = set(reader.fieldnames or ())
        amount_field = 'net_amount' if 'net_amount' in columns else 'payout_amount'
        missing = (REQUIRED_COLUMNS | {amount_field}) - columns
        if missing:
            raise ValueError(f'{path.name}: missing columns {", ".join(sorted(missing))}')
        for row in reader:
            if row['status'] != 'SENT':
                continue
            location = f'{path.name}, line {reader.line_num}'
            merchant, iban, payout, currency = (
                (row[field] or '').strip() for field in
                ('merchant_id', 'beneficiary_account_id', 'payout_id', 'currency'))
            if not all((merchant, iban, payout, currency)):
                raise ValueError(f'{location}: incomplete payout or account details')
            amount = _money(row[amount_field], f'{location}, {amount_field}')
            by_account[merchant, iban].append((payout, currency, amount, row['bank_transfer_reference'] or ''))
    return by_account


def _load_accounts(keys):
    accounts = {}
    if keys:
        cursor = create_sql_connection()
        with closing(cursor.connection), closing(cursor):
            for merchant, iban in sorted(keys):
                cursor.execute('SELECT account_number, iban, balance FROM dbo.merchant_payout_accounts '
                               'WHERE merchant_id = ? AND iban = ?', merchant, iban)
                matches = cursor.fetchall()
                if len(matches) != 1:
                    raise ValueError(f'Expected one matching payout account for merchant {merchant}, found {len(matches)}')
                bank_id, bank_account_id, balance = matches[0]
                bank_account_id = str(bank_account_id or '').strip()
                if not bank_id or not re.fullmatch(r'[A-Za-z0-9_-]+', bank_account_id):
                    raise ValueError(f'Invalid bank account details for merchant {merchant}')
                location = f'SQL opening balance for merchant {merchant}, account ending in {bank_account_id[-4:]}'
                opening = Decimal('0.00') if balance is None else _money(balance, location)
                accounts[merchant, iban] = (str(bank_id), bank_account_id, opening)
    return accounts


def generate_bank_statements(payout_directory=PAYOUT_DIRECTORY, *, output_directory=BANK_STATEMENT_DIRECTORY,
                             on_written=None):
    """Replay all available dated files in order, starting at each account's SQL balance."""
    output_directory = Path(output_directory).resolve()
    if not output_directory.is_relative_to(OUTPUT_DIRECTORY):
        raise ValueError('Output directory must be inside BatchFilesCreation')
    daily_payouts = {}
    keys = set()
    for path in Path(payout_directory).iterdir():
        match = PAYOUT_FILENAME.fullmatch(path.name)
        if not match or not path.is_file():
            continue
        stamp = match[1]
        iso = len(stamp.split('-')[0]) == 4
        payout_day = date.fromisoformat(stamp) if iso else datetime.strptime(stamp, '%d-%m-%Y').date()
        day = payout_day + timedelta(days=1)
        if day in daily_payouts:
            raise ValueError(f'Multiple payout files for {payout_day}')
        filename_date = day.isoformat() if iso else f'{day.day}-{day.month}-{day.year}'
        payouts = _read_payouts(path)
        daily_payouts[day] = filename_date, payouts
        keys.update(payouts)

    accounts = _load_accounts(keys)
    contract = json.loads(CONTRACT_PATH.read_text(encoding='utf-8'))
    columns = [name for name, _ in contract['csv']['bank_statement_ACCOUNT_DATE.csv']]
    balances = {}
    reports = defaultdict(list)
    for day, (filename_date, payouts) in sorted(daily_payouts.items()):
        for key, movements in sorted(payouts.items()):
            merchant, _ = key
            bank_id, iban, opening = accounts[key]
            balance = balances.get(key, opening)
            statement_id = _stable_id('statement', iban, day.isoformat())
            path = output_directory / f'bank_statement_{iban}_{filename_date}.CSV'
            occurrences = Counter()
            for payout, currency, amount, reference in movements:
                occurrences[payout] += 1
                balance += amount
                direction = 'credit' if amount > 0 else 'debit' if amount < 0 else 'of zero'
                reports[path].append(dict(
                    statement_id=statement_id, bank_id=bank_id, bank_account_id=iban, merchant_id=merchant,
                    bank_entry_id=_stable_id('bank_entry', statement_id, merchant, payout, occurrences[payout]),
                    booking_date=day.isoformat(), value_date=day.isoformat(), currency=currency,
                    credit_amount=f'{max(0, amount):.2f}', debit_amount=f'{max(0, -amount):.2f}',
                    transfer_reference=reference, description=f'Payout {direction} ({payout})',
                    balance_after=f'{balance:.2f}',
                ))
            balances[key] = balance

    output_directory.mkdir(parents=True, exist_ok=True)
    # A corrected payout file may leave a previously booked account with no SENT rows.
    processed_dates = {stamp for stamp, _ in daily_payouts.values()}
    for path in output_directory.glob('bank_statement_*.CSV'):
        if path.stem.rsplit('_', 1)[-1] in processed_dates:
            reports.setdefault(path, [])
    generated = []
    for path, rows in reports.items():
        if not write_csv_if_changed(path, columns, rows):
            continue
        if on_written is not None:
            on_written(path)
        generated.append({'path': str(path), 'rows': len(rows)})
    return generated


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--payout-dir', type=Path, default=PAYOUT_DIRECTORY)
    args = parser.parse_args()
    print(json.dumps(generate_bank_statements(args.payout_dir), indent=2))
