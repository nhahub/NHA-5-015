"""Publish the August–November 2026 backfill and generate its local batch reports."""
import csv
import json
import random
import sqlite3
import sys
from collections import defaultdict
from contextlib import closing
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parents[1]))

from BatchFilesCreation.bank_statement_generator import generate_bank_statements
from BatchFilesCreation.fitch_succeeded_capture_results import _atomic_write, expected_settlement_date
from BatchFilesCreation.payout_allocations_generator import generate_payout_allocations
from BatchFilesCreation.payouts_file_generator import generate_payout_files
from BatchFilesCreation.settlement_file_generator import generate_settlement_files
from BatchFilesCreation.succeeded_refund_results import COLUMNS, REFUND_CSV
from scenarios import END, NORMAL, build_plan, load_profiles
from utils.EventHubs_interface import create_event_hub_producer, send_event_hubs_message


def prepare(db):
    with db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, slot INTEGER NOT NULL, '
                   'scenario TEXT NOT NULL, payload TEXT NOT NULL, capture_reference TEXT NOT NULL, '
                   'accepted INTEGER NOT NULL DEFAULT 0)')
        db.execute('CREATE INDEX IF NOT EXISTS unsent ON events(id) WHERE accepted = 0')
        if db.execute('SELECT 1 FROM events LIMIT 1').fetchone():
            return
        plan = build_plan(load_profiles(), random.Random())
        db.executemany('INSERT INTO events(slot, scenario, payload, capture_reference) VALUES (?, ?, ?, ?)',
                       ((slot, scenario, json.dumps(payload, ensure_ascii=False), reference)
                        for slot, scenario, payload, reference in plan))


def publish(db):
    if not db.execute('SELECT 1 FROM events WHERE accepted = 0 LIMIT 1').fetchone():
        return
    with closing(create_event_hub_producer()) as producer:
        while True:
            with db:
                # Serialize sends across simultaneous launches. Commit only after Event Hubs acknowledges.
                db.execute('BEGIN IMMEDIATE')
                row = db.execute('SELECT id, payload FROM events WHERE accepted = 0 ORDER BY id LIMIT 1').fetchone()
                if row is None:
                    return
                event_number, message = row
                send_event_hubs_message(message, producer=producer)
                db.execute('UPDATE events SET accepted = 1 WHERE id = ?', (event_number,))
            if event_number % 250 == 0:
                print(f'Accepted through event {event_number}', flush=True)


def write_extract(path, columns, rows):
    def write(file):
        writer = csv.writer(file)
        writer.writerow(columns)
        writer.writerows(rows)
    _atomic_write(path, write)


def generate_reports(db, root):
    captures = root / 'succeeded_capture_results'
    refunds = root / 'succeeded_refund_results'
    settlements = root / 'settlements'
    payouts = root / 'payouts'
    captures.mkdir(exist_ok=True)
    refunds.mkdir(exist_ok=True)
    sales = defaultdict(list)
    returns = []
    # All fifteen workbook exceptions are deliberately ineligible for settlement,
    # including the nominally successful but unverified capture results.
    for message, reference in db.execute('SELECT payload, capture_reference FROM events '
                                         'WHERE accepted = 1 AND scenario IN (?, ?) ORDER BY id', (NORMAL, 'refund')):
        payload = json.loads(message)
        if payload['event_type'] == 'capture_result' and payload['status'] == 'succeeded':
            stamp = payload['processor_event_time']
            sales[stamp[:10]].append((message, expected_settlement_date(stamp)))
        elif payload['event_type'] == 'refund.updated' and payload['data']['status'] == 'SUCCEEDED':
            returns.append((message, expected_settlement_date(payload['data']['status_updated_at']), reference))
    for day, rows in sales.items():
        write_extract(captures / f'succeeded_capture_results_{day}.csv', ('payload', 'expected_settlement_date'), rows)
    write_extract(refunds / REFUND_CSV, COLUMNS, returns)
    generate_settlement_files(captures, output_directory=settlements, refund_directory=refunds)
    generate_payout_files(settlements, output_directory=payouts, as_of=END.date() + timedelta(days=7))
    generate_payout_allocations(payouts, settlement_directory=settlements, output_directory=root / 'payout_allocations')
    generate_bank_statements(payouts, output_directory=root / 'bank_statement')


def main():
    with closing(sqlite3.connect(ROOT / 'backfill.sqlite3', timeout=60)) as db:
        prepare(db)
        total, remaining = db.execute('SELECT COUNT(*), SUM(1 - accepted) FROM events').fetchone()
        print(f'732 historical slots, {total} events, {remaining} left to send.', flush=True)
        publish(db)
        with db:
            db.execute('BEGIN IMMEDIATE')
            generate_reports(db, ROOT)
    print(f'All events acknowledged. Local batch reports are in {ROOT}')


if __name__ == '__main__':
    main()
