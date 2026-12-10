import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from BatchFilesCreation.payout_allocations_generator import OUTPUT_DIRECTORY, generate_payout_allocations


class AllocationTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=OUTPUT_DIRECTORY)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / 'allocations'
        self.written = Mock()

    def write(self, filename, header, rows):
        with (self.root / filename).open('w', newline='') as file:
            writer = csv.writer(file)
            writer.writerow(header.split())
            writer.writerows(rows)

    def settlement(self, day, rows):
        self.write(f'settlement_entries_{day}.csv',
                   'processor processor_account_id merchant_id settlement_currency entry_id record_status net_amount', rows)

    def payouts(self, day, rows):
        self.write(f'payouts_{day}.CSV', 'processor processor_account_id merchant_id currency payout_id payout_amount status', rows)

    def generate(self):
        return generate_payout_allocations(self.root, settlement_directory=self.root,
                                           output_directory=self.output, on_written=self.written)

    def read(self, day):
        with (self.output / f'payout_allocations_{day}.CSV').open(newline='') as file:
            return list(csv.DictReader(file))

    def test_signed_allocations_weekly_update_and_corrections(self):
        key = ['processor', 'account', 'merchant', 'EGP']
        self.settlement('2026-11-30', [key + ['sale', 'POSTED', '10.00'], key + ['refund', 'POSTED', '-1.25'],
                                      key + ['void', 'VOID', '4.00']])
        self.payouts('2026-12-01', [key + ['weekly-id', '8.75', 'SCHEDULED']])
        self.settlement('2026-12-06', [key + ['second-sale', 'POSTED', '3.00']])
        self.payouts('2026-12-07', [key + ['weekly-id', '8.75', 'SENT'], key + ['next-id', '3.00', 'SCHEDULED']])
        self.payouts('2026-12-13', [key + ['next-id', '3.00', 'SENT']])
        self.assertEqual([r['rows'] for r in self.generate()], [2, 1, 0])
        rows = self.read('2026-12-01')
        self.assertEqual([(r['entry_id'], r['allocated_net_amount'], r['payout_id']) for r in rows],
                         [('sale', '10.00', 'weekly-id'), ('refund', '-1.25', 'weekly-id')])
        self.assertEqual(rows[0]['created_at'], '2026-12-01T00:00:00Z')
        self.assertEqual(rows[0]['allocation_source'], 'PROVIDER')
        self.assertNotEqual(rows[0]['allocation_id'], rows[1]['allocation_id'])
        self.assertEqual(self.read('2026-12-07')[0]['payout_id'], 'next-id')
        self.assertEqual(self.generate(), [])
        self.assertEqual(self.written.call_count, 3)
        self.settlement('2026-11-30', [key + ['sale', 'POSTED', '8.75']])
        self.assertEqual([r['rows'] for r in self.generate()], [1])
        self.assertEqual(self.read('2026-12-01')[0]['allocation_id'], rows[0]['allocation_id'])

    def test_scope_or_total_mismatch_does_not_publish(self):
        key = ['p', 'a', 'm', 'USD']
        self.settlement('2026-12-01', [key + ['sale', 'POSTED', '3.00']])
        for currency, amount in [('EGP', '3.00'), ('USD', '5.00')]:
            with self.subTest(currency=currency, amount=amount):
                self.payouts('2026-12-02', [['p', 'a', 'm', currency, 'payout', amount, 'SENT']])
                with self.assertRaises(ValueError):
                    self.generate()
                self.written.assert_not_called()
