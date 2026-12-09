import csv
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from BatchFilesCreation.bank_statement_generator import generate_bank_statements
from BatchFilesCreation.fitch_succeeded_capture_results import OUTPUT_DIRECTORY, extract_succeeded_capture_results
from BatchFilesCreation.payout_allocations_generator import generate_payout_allocations
from BatchFilesCreation.payouts_file_generator import generate_payout_files
from BatchFilesCreation.settlement_file_generator import generate_settlement_files
from BatchFilesCreation.succeeded_refund_results import REFUND_CSV, extract_succeeded_refund_results
from Transactions_tests.refund_history import available_actions, read_refunds
from paylens_ui.services import RefundWorker
from utils.EventHubs_interface import send_event_hubs_message


class RefundTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=OUTPUT_DIRECTORY)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.history = self.root / 'history'
        self.history.mkdir()
        self.capture = dict(event_type='capture_result', event_id='evt1', status='succeeded', merchant_id='1',
                            order_reference='order', payment_id='payment', processor='processor',
                            processor_capture_reference='cap1', currency='EGP', captured_amount_minor=500,
                            processor_event_time='2026-12-01T10:00:00Z')
        self.log = self.history / 'event_history_2026-12-01.json'
        self.log.write_text(json.dumps([dict(payload=self.capture, outcome='accepted')]))
        clock = patch('Transactions_tests.generate_refund.utc_now', return_value='2026-12-01T12:00:00Z')
        clock.start()
        self.addCleanup(clock.stop)
        sender = patch('paylens_ui.services.send_event_hubs_message')
        self.sender = sender.start()
        self.addCleanup(sender.stop)

    def send(self, action):
        RefundWorker(self.history, Mock(), action).send()
        return read_refunds(self.history)[-1]['payload']

    def extract_refunds(self):
        return extract_succeeded_refund_results(self.history, output_directory=self.root / 'refunds')

    def settle(self, today=date(2026, 12, 2)):
        self.extract_refunds()
        return generate_settlement_files(self.root / 'captures', refund_directory=self.root / 'refunds',
                                         output_directory=self.root / 'settlements', today=today)

    def test_new_request_keeps_pending_funds_refund_and_uses_another_capture(self):
        self.send('REQUEST')
        pending = self.send('PENDING_FUNDS')
        prior = read_refunds(self.history)
        self.assertEqual(set(available_actions(prior)), {'REQUEST', 'SUCCEEDED', 'FAILED'})
        with self.assertRaisesRegex(ValueError, 'No successful capture'):
            self.send('REQUEST')
        other = dict(self.capture, payment_id='other', processor_capture_reference='cap2', event_id='evt2')
        self.log.write_text(json.dumps([dict(payload=p, outcome='accepted') for p in (self.capture, other)]))
        new = self.send('REQUEST')
        self.assertEqual(new['data']['payment_id'], 'other')
        self.assertEqual(new['refund_version'], 1)
        self.assertNotEqual(new['data']['refund_id'], pending['data']['refund_id'])
        self.assertEqual(self.send('SUCCEEDED')['data']['refund_id'], new['data']['refund_id'])
        self.assertEqual(read_refunds(self.history)[:len(prior)], prior)

    def test_retry_keeps_event_identity_and_final_status_is_terminal(self):
        self.sender.side_effect = OSError('offline')
        with self.assertRaises(OSError):
            self.send('REQUEST')
        pending = read_refunds(self.history)
        self.assertEqual(available_actions(pending), ('REQUEST',))
        self.sender.side_effect = None
        first = self.send('REQUEST')
        self.assertEqual(first, pending[-1]['payload'])
        self.assertEqual(first['data']['status'], 'PENDING')
        self.assertIsNone(first['data']['refund_reference'])
        self.assertEqual(first['data']['requested_at'], first['event_time'])
        failed = self.send('FAILED')
        self.assertEqual(failed['refund_version'], 2)
        self.assertIsNone(failed['data']['refund_reference'])
        captures = self.root / 'captures'
        captures.mkdir()
        self.assertEqual(self.settle(), [])
        with self.assertRaises(ValueError):
            self.send('SUCCEEDED')
        again = self.send('REQUEST')
        self.assertNotEqual(again['data']['refund_id'], failed['data']['refund_id'])
        succeeded = self.send('SUCCEEDED')
        self.assertTrue(succeeded['data']['refund_reference'])
        with self.assertRaisesRegex(ValueError, 'No successful capture'):
            self.send('REQUEST')
        client = Mock()
        send_event_hubs_message(json.dumps(succeeded), producer=client)
        client.create_batch.assert_called_once_with(partition_key='payment')

    def test_successful_refund_reduces_settlement_payout_allocation_and_bank_credit_once(self):
        request = self.send('REQUEST')
        final = self.send('SUCCEEDED')
        for key in ('refund_id', 'processor_refund_id', 'merchant_id', 'payment_id', 'processor',
                    'order_reference', 'currency', 'refund_amount_minor', 'requested_at'):
            self.assertEqual(request['data'][key], final['data'][key])
        self.assertNotEqual(request['event_id'], final['event_id'])
        sales = [self.capture, dict(self.capture, payment_id='other', event_id='evt2',
                                    processor_capture_reference='cap2', captured_amount_minor=800)]
        self.log.write_text(json.dumps([dict(payload=s, outcome='accepted') for s in sales]))
        captures, settlements, payouts, allocations, bank = [
            self.root / name for name in ('captures', 'settlements', 'payouts', 'allocations', 'bank')]
        extract_succeeded_capture_results(self.history, output_directory=captures, today=date(2026, 12, 2))
        with patch('BatchFilesCreation.settlement_file_generator._load_accounts',
                   return_value={('1', 'processor'): (Decimal(0), Decimal(0), 'EGP', 'acct')}):
            self.assertEqual(self.settle()[0]['rows'], 3)
            self.assertEqual(self.settle(), [])
        with patch('BatchFilesCreation.payouts_file_generator._load_payout_settings',
                   return_value=({'1': 'IBAN'}, {('1', 'processor', 'acct'): 'daily'})):
            generate_payout_files(settlements, output_directory=payouts)
        generate_payout_allocations(payouts, settlement_directory=settlements, output_directory=allocations)
        with patch('BatchFilesCreation.bank_statement_generator._load_accounts',
                   return_value={('1', 'IBAN'): ('001', 'IBAN', Decimal(100))}):
            generate_bank_statements(payouts, output_directory=bank)

        def rows(folder):
            with next(folder.glob('*')).open(newline='') as file:
                return list(csv.DictReader(file))

        refund, = [r for r in rows(settlements) if r['entry_type'] == 'REFUND']
        sale, = [r for r in rows(settlements) if r['entry_type'] == 'SALE' and r['processor_capture_id'] == 'cap1']
        self.assertEqual(refund['original_entry_id'], sale['entry_id'])
        self.assertEqual((refund['net_amount'], refund['processor_capture_id']), ('-5.00', 'cap1'))
        self.assertEqual(rows(payouts)[0]['payout_amount'], '8.00')
        allocated, = [r for r in rows(allocations) if r['entry_id'] == refund['entry_id']]
        self.assertEqual(allocated['allocated_net_amount'], '-5.00')
        self.assertEqual(rows(bank)[0]['balance_after'], '108.00')

    def test_pending_funds_has_no_movement_and_refund_only_day_becomes_a_bank_debit(self):
        self.send('REQUEST')
        second = self.send('PENDING_FUNDS')
        self.assertEqual(second['refund_version'], 2)
        self.assertIsNone(second['data']['refund_reference'])
        captures = self.root / 'captures'
        captures.mkdir()
        settlements = self.root / 'settlements'
        with patch('BatchFilesCreation.settlement_file_generator._load_accounts',
                   return_value={('1', 'processor'): (Decimal(0), Decimal(0), 'EGP', 'acct')}):
            self.assertEqual(self.settle(), [])
            self.assertEqual(self.send('SUCCEEDED')['refund_version'], 3)
            self.assertEqual(self.settle()[0]['rows'], 1)
        payouts = self.root / 'payouts'
        with patch('BatchFilesCreation.payouts_file_generator._load_payout_settings',
                   return_value=({'1': 'IBAN'}, {('1', 'processor', 'acct'): 'daily'})):
            generate_payout_files(settlements, output_directory=payouts)
        allocations = self.root / 'allocations'
        generate_payout_allocations(payouts, settlement_directory=settlements, output_directory=allocations)
        with next(allocations.glob('*.CSV')).open(newline='') as file:
            self.assertEqual(next(csv.DictReader(file))['allocated_net_amount'], '-5.00')
        bank = self.root / 'bank'
        with patch('BatchFilesCreation.bank_statement_generator._load_accounts',
                   return_value={('1', 'IBAN'): ('001', 'IBAN', Decimal(100))}):
            generate_bank_statements(payouts, output_directory=bank)
        with next(bank.glob('*.CSV')).open(newline='') as file:
            entry = next(csv.DictReader(file))
        self.assertEqual((entry['debit_amount'], entry['credit_amount'], entry['balance_after']),
                         ('5.00', '0.00', '95.00'))

    def test_refund_immediately_generates_future_dated_report_linked_to_archived_capture(self):
        captures = self.root / 'captures'
        extract_succeeded_capture_results(self.history, output_directory=captures, today=date(2026, 12, 2))
        with patch('BatchFilesCreation.settlement_file_generator._load_accounts',
                   return_value={('1', 'processor'): (Decimal(0), Decimal(0), 'EGP', 'acct')}):
            original = Path(self.settle()[0]['path'])
            original_bytes = original.read_bytes()
            with original.open(newline='') as file:
                sale = next(csv.DictReader(file))
            next(captures.glob('*.csv')).unlink()
            self.send('REQUEST')
            with patch('Transactions_tests.generate_refund.utc_now', return_value='2026-12-03T12:00:00Z'):
                self.sender.side_effect = OSError('offline')
                with self.assertRaises(OSError):
                    self.send('SUCCEEDED')
                self.assertEqual(self.extract_refunds()['rows'], 0)
                self.sender.side_effect = None
                final = self.send('SUCCEEDED')
            self.assertEqual(self.extract_refunds()['rows'], 1)
            with (self.root / 'refunds' / REFUND_CSV).open(newline='') as file:
                row, = csv.DictReader(file)
            self.assertEqual(json.loads(row['payload']), final)
            self.assertEqual((row['expected_settlement_date'], row['capture_reference']), ('2026-12-06', 'cap1'))
            # Replaying the journal after a lost checkpoint must not insert the refund twice.
            Path(self.extract_refunds()['checkpoint']).unlink()
            self.assertEqual(self.extract_refunds()['rows'], 0)
            new = Path(self.settle(date(2026, 12, 3))[0]['path'])
            with new.open(newline='') as file:
                refund, = csv.DictReader(file)
            self.assertEqual(new.name, 'settlement_entries_2026-12-06.csv')
            self.assertEqual(refund['settlement_date'], row['expected_settlement_date'])
            self.assertEqual(refund['original_entry_id'], sale['entry_id'])
            self.assertEqual(original.read_bytes(), original_bytes)
            self.assertEqual(self.settle(date(2026, 12, 6)), [])

    def test_due_refund_corrects_same_date_report_and_keeps_archived_sale(self):
        captures = self.root / 'captures'
        extract_succeeded_capture_results(self.history, output_directory=captures, today=date(2026, 12, 2))
        with patch('BatchFilesCreation.settlement_file_generator._load_accounts',
                   return_value={('1', 'processor'): (Decimal(0), Decimal(0), 'EGP', 'acct')}):
            report = Path(self.settle()[0]['path'])
            next(captures.glob('*.csv')).unlink()
            self.send('REQUEST')
            self.send('SUCCEEDED')
            correction, = self.settle()
            self.assertEqual((Path(correction['path']), correction['report_version'], correction['rows']),
                             (report, 2, 2))
            with report.open(newline='') as file:
                sale, refund = csv.DictReader(file)
            self.assertEqual(refund['original_entry_id'], sale['entry_id'])
            self.assertEqual(self.settle(), [])
