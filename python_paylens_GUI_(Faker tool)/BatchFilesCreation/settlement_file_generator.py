"""Generate dated settlement reports from the extracted payment movements."""

import argparse
import csv
import json
import sys
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime, time, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5


if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from BatchFilesCreation.fitch_succeeded_capture_results import (
    CAPTURE_DIRECTORY, CAPTURE_RESULT_TYPES, OUTPUT_DIRECTORY,
    SETTLEMENT_DIRECTORY, _atomic_write, extract_succeeded_capture_results,
)
from BatchFilesCreation.succeeded_refund_results import REFUND_CSV, REFUND_DIRECTORY, extract_succeeded_refund_results
from utils.Sql_interface import create_sql_connection
from utils.generate_random_ids import generate_uuid


CONTRACT_PATH = OUTPUT_DIRECTORY.parent / 'paylens_ui' / 'contracts.json'
CONTRACT_NAME = 'settlement_entries_DATE.csv'
CENT = Decimal('0.01')
FX_RATE = Decimal('1.00000000')


def _required(data, key):
    value = data.get(key)
    if value is None or value == '':
        raise ValueError(f'Missing {key}')
    return value


def _money(value):
    amount = Decimal(str(value))
    if not amount.is_finite():
        raise ValueError('Amount must be finite')
    return amount.quantize(CENT)


def _movement(payload, settlement_date):
    event_type = _required(payload, 'event_type')
    if event_type in CAPTURE_RESULT_TYPES:
        entry_type, minor_key = 'SALE', 'captured_amount_minor'
        data = payload
    elif event_type in ('refund', 'refund.updated'):
        entry_type, minor_key = 'REFUND', 'refund_amount_minor'
        data = payload.get('data', payload)
    else:
        raise ValueError(f'Unsupported payment movement {event_type!r}')

    gross_amount = data.get('gross_amount')
    if gross_amount is None:
        minor = Decimal(str(_required(data, minor_key)))
        if not minor.is_finite() or minor != minor.to_integral_value():
            raise ValueError(f'{minor_key} must be an integer')
        gross_amount = minor.scaleb(-2)
    gross_amount = _money(gross_amount)
    if entry_type == 'REFUND' and gross_amount:
        gross_amount = -abs(gross_amount)

    stamp = (data.get('processor_event_time') or data.get('processor_updated_at')
             or payload.get('event_time') or payload.get('emitted_at'))
    utc_time = time.min
    if stamp:
        timestamp = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
        if timestamp.tzinfo is None:
            raise ValueError('Payment movement timestamp must include a timezone')
        utc_time = timestamp.astimezone(timezone.utc).time()
    event_time = datetime.combine(settlement_date, utc_time, tzinfo=timezone.utc)

    capture_reference = data.get('processor_capture_reference') or data.get('capture_reference')
    if entry_type == 'SALE' and not capture_reference:
        raise ValueError('Missing processor_capture_reference')
    movement = {
        'processor': str(_required(data, 'processor')),
        'merchant_id': str(_required(data, 'merchant_id')),
        'entry_type': entry_type,
        'processor_payment_id': str(_required(data, 'payment_id')),
        'processor_capture_id': str(capture_reference) if capture_reference else '',
        'original_entry_id': '',
        'event_time': event_time.isoformat().replace('+00:00', 'Z'),
        'settlement_date': settlement_date.isoformat(),
        'record_status': 'POSTED',
        'gross_amount': str(gross_amount),
        'transaction_currency': str(data.get('transaction_currency') or _required(data, 'currency')),
        'fx_rate': str(FX_RATE),
    }
    movement_reference = payload.get('event_id') or capture_reference or data.get('refund_id')
    identity = (movement['processor'], movement['merchant_id'], movement['processor_payment_id'],
                entry_type, movement_reference)
    return identity, movement


def _read_movements(capture_directory):
    groups = defaultdict(list)
    occurrences = Counter()
    for path in sorted(capture_directory.glob('succeeded_capture_results_*.csv')):
        with path.open(encoding='utf-8-sig', newline='') as file:
            rows = csv.DictReader(file)
            if not {'payload', 'expected_settlement_date'} <= set(rows.fieldnames or ()):
                raise ValueError(f'{path.name}: expected payload and expected_settlement_date columns')
            for row in rows:
                try:
                    settlement_date = date.fromisoformat(row['expected_settlement_date'])
                    identity, movement = _movement(json.loads(row['payload']), settlement_date)
                except (AttributeError, TypeError, ValueError, InvalidOperation) as exc:
                    raise ValueError(f'{path.name}, line {rows.line_num}: {exc}') from exc
                occurrences[identity] += 1
                entry_key = json.dumps([*identity, occurrences[identity]])
                movement['entry_id'] = f'entry_{uuid5(NAMESPACE_URL, entry_key)}'
                groups[settlement_date].append(movement)
    return groups


def _capture_key(row):
    return (row['merchant_id'], row['processor'], row['processor_payment_id'], row['processor_capture_id'])


def _add_refunds(groups, refund_directory, settlement_directory):
    path = refund_directory / REFUND_CSV
    if not path.exists():
        return
    refunds = []
    with path.open(encoding='utf-8-sig', newline='') as file:
        for row in csv.DictReader(file):
            day = date.fromisoformat(row['expected_settlement_date'])
            payload = json.loads(row['payload'])
            _, movement = _movement(payload, day)
            movement['processor_capture_id'] = row['capture_reference'] or movement['processor_capture_id']
            refund_id = payload['data']['refund_id']
            movement['entry_id'] = f"entry_{uuid5(NAMESPACE_URL, 'refund:' + refund_id)}"
            refunds.append((day, movement))
    if not refunds:
        return

    # A capture can have settled in an earlier report whose input CSV was archived.
    sales = defaultdict(set)
    for report in settlement_directory.glob('settlement_entries_*.csv'):
        with report.open(encoding='utf-8-sig', newline='') as file:
            for row in csv.DictReader(file):
                if row['entry_type'] == 'SALE' and row['processor_capture_id']:
                    sales[_capture_key(row)].add((date.fromisoformat(row['settlement_date']), row['entry_id']))
    for day, movements in groups.items():
        for row in movements:
            if row['entry_type'] == 'SALE':
                sales[_capture_key(row)].add((day, row['entry_id']))
    for day, refund in refunds:
        matches = {entry for sale_day, entry in sales.get(_capture_key(refund), ()) if sale_day <= day}
        if len(matches) > 1:
            raise ValueError(f"Ambiguous settled capture reference {refund['processor_capture_id']!r} for {refund['entry_id']}")
        refund['original_entry_id'] = next(iter(matches), '')
        groups[day].append(refund)


def _account_query(cursor):
    cursor.execute('SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = ?',
                   'merchant_processor_accounts')
    columns = {row[0].lower() for row in cursor.fetchall()}
    required = {'merchant_id', 'fixed_fee_minor', 'commission_rate_percent',
                'settlement_currency', 'processor_account_id'}
    if missing := required - columns:
        raise ValueError(f'merchant_processor_accounts is missing columns: {", ".join(sorted(missing))}')
    select = ('SELECT TOP (2) a.fixed_fee_minor, a.commission_rate_percent, a.settlement_currency, a.processor_account_id '
              'FROM merchant_processor_accounts AS a ')
    if 'processor_code' in columns:
        return select + 'WHERE a.merchant_id = ? AND a.processor_code = ?'
    if 'processor' in columns:
        return select + 'WHERE a.merchant_id = ? AND a.processor = ?'
    if 'processor_id' in columns:
        return (select + 'JOIN processors AS p ON p.processor_id = a.processor_id '
                'WHERE a.merchant_id = ? AND p.processor_code = ?')
    raise ValueError('merchant_processor_accounts has no processor key')


def _load_accounts(keys):
    cursor = create_sql_connection()
    with closing(cursor.connection), closing(cursor):
        query = _account_query(cursor)
        accounts = {}
        for merchant_id, processor in sorted(keys):
            cursor.execute(query, merchant_id, processor)
            matches = cursor.fetchall()
            if len(matches) != 1:
                raise ValueError(f'Expected one processor account for merchant {merchant_id} '
                                 f'and processor {processor}, found {len(matches)}')
            fixed_fee_minor, commission_rate_percent, currency, account_id = matches[0]
            if not currency or not account_id:
                raise ValueError(f'Incomplete account for merchant {merchant_id} and processor {processor}')
            accounts[merchant_id, processor] = (
                Decimal(fixed_fee_minor).scaleb(-2),
                Decimal(str(commission_rate_percent)).scaleb(-2),
                str(currency),
                str(account_id),
            )
        return accounts


def _write_report(path, columns, movements):
    report_id = f'report_{generate_uuid()}'
    batch_id = f'batch_{generate_uuid()}'
    version = 1
    if path.exists():
        with path.open(encoding='utf-8-sig', newline='') as file:
            reader = csv.DictReader(file)
            previous = list(reader)
        if previous:
            report_id = previous[0]['report_id']
            batch_id = previous[0]['settlement_batch_id']
            version = int(previous[0]['report_version'])
            # Refund corrections retain booked sales, even if their capture extracts were archived.
            # Also retain refunds already posted by earlier versions of the generator.
            has_refunds = any(row['entry_type'] == 'REFUND' for row in movements)
            current_ids = {row['entry_id'] for row in movements}
            movements.extend(row for row in previous if row['entry_id'] not in current_ids
                             and (has_refunds or row['entry_type'] == 'REFUND'))
            if has_refunds:
                positions = {row['entry_id']: index for index, row in enumerate(previous)}
                movements.sort(key=lambda row: positions.get(row['entry_id'], len(previous)))
            expected = [dict(row, report_id=report_id, report_version=str(version),
                             settlement_batch_id=batch_id) for row in movements]
            if reader.fieldnames == columns and previous == expected:
                return None
            version += 1

    def write(file):
        writer = csv.DictWriter(file, fieldnames=columns)
        writer.writeheader()
        for row in movements:
            writer.writerow(dict(row, report_id=report_id, report_version=version,
                                 settlement_batch_id=batch_id))

    _atomic_write(path, write)
    return version


def generate_settlement_files(capture_directory=CAPTURE_DIRECTORY, *, output_directory=SETTLEMENT_DIRECTORY,
                              refund_directory=REFUND_DIRECTORY, history_directory=None, today=None, on_written=None):
    """Write new or changed reports and return their paths, versions, and row counts."""
    capture_directory = Path(capture_directory).expanduser().resolve()
    output_directory = Path(output_directory).expanduser().resolve()
    if not output_directory.is_relative_to(OUTPUT_DIRECTORY):
        raise ValueError('Output directory must be inside BatchFilesCreation')
    if history_directory is not None:
        extract_succeeded_capture_results(history_directory, output_directory=capture_directory, today=today)
        extract_succeeded_refund_results(history_directory, output_directory=refund_directory)
    if not capture_directory.is_dir():
        raise FileNotFoundError(f'Capture CSV directory does not exist: {capture_directory}')
    contract = json.loads(CONTRACT_PATH.read_text(encoding='utf-8'))
    columns = [name for name, _ in contract['csv'][CONTRACT_NAME] if name != 'source_reference']
    groups = _read_movements(capture_directory)
    _add_refunds(groups, Path(refund_directory), output_directory)
    output_directory.mkdir(parents=True, exist_ok=True)
    if not groups:
        return []

    keys = {(row['merchant_id'], row['processor']) for rows in groups.values() for row in rows}
    accounts = _load_accounts(keys)
    reports = []
    for settlement_date, rows in sorted(groups.items()):
        for row in rows:
            fixed_fee, commission_rate, currency, account_id = accounts[row['merchant_id'], row['processor']]
            gross_settlement_amount = _money(Decimal(row['gross_amount']) * FX_RATE)
            fee = _money(fixed_fee + abs(gross_settlement_amount) * commission_rate)
            row.update(processor_account_id=account_id, settlement_currency=currency,
                       gross_settlement_amount=str(gross_settlement_amount),
                       fee_amount=str(fee), net_amount=str(_money(gross_settlement_amount - fee)))
        path = output_directory / f'settlement_entries_{settlement_date.isoformat()}.csv'
        version = _write_report(path, columns, rows)
        if version is not None:
            if on_written is not None:
                on_written(path)
            reports.append({'path': str(path), 'report_version': version, 'rows': len(rows)})
    return reports


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--capture-dir', type=Path, default=CAPTURE_DIRECTORY,
                        help='Directory containing succeeded_capture_results_*.csv')
    parser.add_argument('--refund-dir', type=Path, default=REFUND_DIRECTORY)
    parser.add_argument('--history-dir', type=Path, help='Refresh both extracts from this history before settling')
    args = parser.parse_args()
    print(json.dumps(generate_settlement_files(args.capture_dir, refund_directory=args.refund_dir,
                                               history_directory=args.history_dir), indent=2))
