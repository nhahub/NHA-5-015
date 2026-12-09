import csv
import json
import sqlite3
import unittest
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import main
from scenarios import EXCEPTIONS, MERCHANTS, NORMAL


class BackfillTests(unittest.TestCase):
    def test_full_historical_run_and_resume(self):
        profiles = {i: ([f'token-{i}-1', f'token-{i}-2'], [f'term-{i}'], 'PROC') for i in MERCHANTS}
        with closing(sqlite3.connect(':memory:')) as db, TemporaryDirectory(dir=main.ROOT) as tmp:
            with patch('main.load_profiles', return_value=profiles) as load:
                main.prepare(db)
                main.prepare(db)
                load.assert_called_once()
            slots = defaultdict(list)
            for slot, scenario, message in db.execute('SELECT slot, scenario, payload FROM events ORDER BY id'):
                slots[slot].append((scenario, json.loads(message)))
            self.assertEqual(len(slots), 732)
            self.assertEqual(Counter(events[0][0] for events in slots.values()),
                             {NORMAL: 702, 'refund': 15, **dict.fromkeys(EXCEPTIONS, 1)})
            days = Counter(events[0][1]['event_time'][:10] for events in slots.values())
            self.assertEqual((len(days), min(days), max(days), set(days.values())),
                             (122, '2026-08-01', '2026-11-30', {6}))
            successes = {}
            refund_status = Counter()
            exceptions = {}
            for events in slots.values():
                scenario = events[0][0]
                payloads = [event for _, event in events]
                if scenario == 'refund':
                    request, response = payloads
                    data = response['data']
                    capture = successes.pop(data['payment_id'])
                    self.assertLess(capture['event_time'], request['event_time'])
                    self.assertEqual(request['data']['refund_id'], data['refund_id'])
                    self.assertEqual(data['refund_amount_minor'], capture['captured_amount_minor'])
                    refund_status[data['status']] += 1
                elif scenario == NORMAL:
                    request, auth, expected, capture, delivered = payloads
                    self.assertEqual([p['event_type'] for p in payloads],
                                     ['authorization_requested', 'authorization_result', 'capture_expected',
                                      'capture_result', 'order_fulfillment_updated'])
                    self.assertEqual(len({p['payment_id'] for p in payloads}), 1)
                    self.assertEqual(delivered['fulfillment_version'], 2)
                    self.assertEqual(delivered['fulfillment_status'], 'delivered')
                    self.assertEqual(auth['processor_reference'], capture['authorization_reference'])
                    self.assertEqual(expected['capture_id'], capture['capture_id'])
                    self.assertEqual(request['requested_amount_minor'], capture['captured_amount_minor'])
                    self.assertTrue(100_000 <= capture['captured_amount_minor'] <= 1_100_000)
                    self.assertEqual(capture['currency'], 'EGP')
                    self.assertTrue(request['payment_method']['token'])
                    self.assertEqual(bool(request['ip_address']), request['channel'] != 'pos')
                    self.assertEqual(bool(request['terminal_id']), request['channel'] == 'pos')
                    successes[capture['payment_id']] = capture
                else:
                    exceptions[scenario] = payloads
                if payloads[0]['event_type'] == 'authorization_requested':
                    start = datetime.fromisoformat(payloads[0]['event_time'])
                    for p in payloads:
                        if p['event_type'] == 'capture_result':
                            self.assertTrue(0 <= (datetime.fromisoformat(p['event_time']) - start).total_seconds() <= 30)
            self.assertEqual(refund_status, {'SUCCEEDED': 13, 'FAILED': 1, 'PENDING_FUNDS': 1})
            self.assertEqual(exceptions['PL-0005'][-1]['retry']['state'], 'exhausted')
            self.assertEqual(exceptions['PL-0007'][-2]['fulfillment_status'], 'delivered')
            self.assertNotEqual(exceptions['PL-0329'][-1]['captured_amount_minor'],
                                exceptions['PL-0329'][0]['requested_amount_minor'])
            self.assertNotEqual(exceptions['PL-0330'][-1]['currency'], exceptions['PL-0330'][0]['currency'])
            self.assertNotIn('token', exceptions['PL-0352'][0]['payment_method'])
            self.assertEqual(exceptions['PL-0353'][0]['requested_amount_minor'], 0)
            self.assertLess(exceptions['PL-0354'][0]['requested_amount_minor'], 0)
            self.assertNotEqual(exceptions['PL-0359'][0]['merchant_id'], exceptions['PL-0359'][1]['merchant_id'])
            self.assertIsNone(exceptions['PL-0362'][1]['authorized_amount_minor'])
            with patch('main.create_event_hub_producer', return_value=Mock()), \
                 patch('main.send_event_hubs_message', side_effect=[None, OSError('offline')]) as first:
                with self.assertRaises(OSError):
                    main.publish(db)
            with patch('main.create_event_hub_producer', return_value=Mock()), patch('main.send_event_hubs_message') as retry:
                main.publish(db)
                self.assertEqual(first.call_args.args, retry.call_args_list[0].args)
                main.publish(db)
                self.assertEqual(retry.call_count, 3577)
            fees = {(str(i), 'PROC'): (Decimal('0'), Decimal('.01'), 'EGP', f'acct{i}') for i in MERCHANTS}
            ibans = {str(i): f'IBAN{i}' for i in MERCHANTS}
            freq = {(str(i), 'PROC', f'acct{i}'): ('weekly' if i == 2 else 'daily') for i in MERCHANTS}
            banks = {(m, iban): ('BANK', iban, Decimal(0)) for m, iban in ibans.items()}
            root = Path(tmp)
            with patch('BatchFilesCreation.settlement_file_generator._load_accounts', return_value=fees), \
                 patch('BatchFilesCreation.payouts_file_generator._load_payout_settings', return_value=(ibans, freq)), \
                 patch('BatchFilesCreation.bank_statement_generator._load_accounts', return_value=banks):
                main.generate_reports(db, root)
            rows = []
            for path in (root / 'settlements').glob('*.csv'):
                with path.open(newline='') as file:
                    rows.extend(csv.DictReader(file))
            self.assertEqual(Counter(r['entry_type'] for r in rows), {'SALE': 702, 'REFUND': 13})
            captures = {r['processor_capture_id']: r['entry_id'] for r in rows if r['entry_type'] == 'SALE'}
            for row in rows:
                if row['entry_type'] == 'REFUND':
                    self.assertEqual(row['original_entry_id'], captures[row['processor_capture_id']])
            for folder in ('payouts', 'payout_allocations', 'bank_statement'):
                self.assertTrue(any((root / folder).glob('*.CSV')))
