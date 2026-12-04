import csv
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from BatchFilesCreation.bank_statement_generator import OUTPUT_DIRECTORY, generate_bank_statements


class BankStatementTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(dir=OUTPUT_DIRECTORY)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def payouts(self, day, rows, amount_field='payout_amount'):
        with (self.folder / f'payouts_{day}.CSV').open('w', newline='') as file:
            writer = csv.writer(file)
            writer.writerow(['merchant_id', 'beneficiary_account_id', 'payout_id', 'status',
                             'currency', amount_field, 'bank_transfer_reference'])
            writer.writerows(rows)

    def generate(self):
        return generate_bank_statements(self.folder, output_directory=self.folder)

    def statement(self, account, day):
        with (self.folder / f'bank_statement_{account}_{day}.CSV').open(newline='') as file:
            return list(csv.DictReader(file))

    @patch('BatchFilesCreation.bank_statement_generator.create_sql_connection')
    def test_sent_movements_and_balance_across_days(self, connect):
        self.payouts('2027-01-01', [('1', 'ACC1', 'weekly', 'SENT', 'EGP', '5', 'ref3')], 'net_amount')
        self.payouts('2026-12-31', [
            ('1', 'ACC1', 'weekly', 'SCHEDULED', 'EGP', '5', ''),
            ('1', 'ACC1', 'daily', 'SENT', 'EGP', '10.25', 'ref1'),
            ('2', 'ACC2', 'other', 'SENT', 'EGP', '1.00', 'ref4'),
            ('1', 'ACC1', 'adjust', 'SENT', 'EGP', '-2.30', 'ref2'),
        ])
        cursor = connect.return_value
        cursor.fetchall.side_effect = [[('001', 'ACC1', Decimal('100.00'))], [('002', 'ACC2', Decimal('10'))]] * 2
        reports = self.generate()
        self.assertEqual(len(reports), 3)
        self.assertEqual([call.args[1:] for call in cursor.execute.call_args_list],
                         [('1', 'ACC1'), ('2', 'ACC2')])
        first, debit = self.statement('ACC1', '2027-01-01')
        weekly, = self.statement('ACC1', '2027-01-02')
        other, = self.statement('ACC2', '2027-01-01')
        self.assertEqual((first['credit_amount'], first['debit_amount'], first['balance_after']),
                         ('10.25', '0.00', '110.25'))
        self.assertEqual((debit['credit_amount'], debit['debit_amount'], debit['balance_after']),
                         ('0.00', '2.30', '107.95'))
        self.assertEqual((weekly['balance_after'], other['balance_after']), ('112.95', '11.00'))
        self.assertEqual((first['bank_id'], first['bank_account_id'], first['merchant_id']), ('001', 'ACC1', '1'))
        self.assertEqual((weekly['transfer_reference'], weekly['booking_date'], weekly['value_date']),
                         ('ref3', '2027-01-02', '2027-01-02'))
        self.assertEqual(first['statement_id'], debit['statement_id'])
        self.assertNotEqual(first['statement_id'], other['statement_id'])
        self.assertNotIn('counterparty_name', first)
        self.assertEqual(len({row['bank_entry_id'] for row in (first, debit, weekly, other)}), 4)
        paths = [Path(report['path']) for report in reports]
        original = [path.read_bytes() for path in paths]
        self.assertEqual(self.generate(), [])
        self.assertEqual([path.read_bytes() for path in paths], original)

    @patch('BatchFilesCreation.bank_statement_generator.create_sql_connection')
    def test_scheduled_only_needs_no_account(self, connect):
        self.payouts('1-12-2026', [('1', 'ACC1', 'weekly', 'SCHEDULED', 'EGP', '5', '')])
        self.assertEqual(self.generate(), [])
        connect.assert_not_called()

    @patch('BatchFilesCreation.bank_statement_generator.create_sql_connection')
    def test_null_opening_balance_starts_at_zero(self, connect):
        self.payouts('1-12-2026', [('1', 'ACC1', 'daily', 'SENT', 'EGP', '5', 'ref')])
        connect.return_value.fetchall.return_value = [('001', 'ACC1', None)]
        self.generate()
        row, = self.statement('ACC1', '2-12-2026')
        self.assertEqual(row['balance_after'], '5.00')

    @patch('BatchFilesCreation.bank_statement_generator.create_sql_connection')
    def test_fractional_cent_opening_balance_fails_before_writing(self, connect):
        self.payouts('1-12-2026', [('1', 'ACC1', 'daily', 'SENT', 'EGP', '5', 'ref')])
        connect.return_value.fetchall.return_value = [('001', 'ACC1', Decimal('1.001'))]
        with self.assertRaisesRegex(ValueError, 'opening balance for merchant 1, account ending in ACC1'):
            self.generate()
        self.assertFalse(list(self.folder.glob('bank_statement_*')))
