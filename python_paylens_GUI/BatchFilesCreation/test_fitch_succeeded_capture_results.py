"""Local fixtures only: no database queries or Event Hubs sends."""
import csv
import json
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from BatchFilesCreation.fitch_succeeded_capture_results import (
    OUTPUT_DIRECTORY, CHECKPOINT_NAME, expected_settlement_date,
    extract_succeeded_capture_results,
)


def capture(event_id='one', **overrides):
    payload = {'event_type': 'capture_result', 'status': 'succeeded',
               'event_id': event_id, 'processor_event_time': '2026-11-26T12:00:00Z',
               'description': 'A comma, a "quote", and نص'}
    payload.update(overrides)
    return {'payload': payload, 'outcome': 'accepted'}


class CaptureExtractionTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(dir=OUTPUT_DIRECTORY)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.history = self.folder / 'history'
        self.history.mkdir()
        self.output = self.folder / 'generated'

    def write_history(self, day, records):
        path = self.history / f'event_history_{day}.json'
        path.write_text(json.dumps(records), encoding='utf-8')
        return path

    def run_extract(self, day):
        return extract_succeeded_capture_results(self.history, output_directory=self.output,
                                                 today=date.fromisoformat(day))

    def read_csv(self, day):
        with (self.output / f'succeeded_capture_results_{day}.csv').open(encoding='utf-8', newline='') as file:
            return list(csv.DictReader(file))

    def test_friday_saturday_weekends_and_cutoff(self):
        for stamp, expected in (
            ('2026-11-25T10:00:00Z', '2026-11-26'),
            ('2026-11-26T23:59:58Z', '2026-11-29'),
            ('2026-11-26T23:59:59Z', '2026-11-29'),
            ('2026-11-26T23:59:59.001Z', '2026-11-30'),
            ('2026-11-27T12:00:00+02:00', '2026-11-29'),
            ('2026-11-28T12:00:00+02:00', '2026-11-29'),
            ('2026-11-29T12:00:00+02:00', '2026-11-30'),
            ('2026-12-31T12:00:00Z', '2027-01-03'),
        ):
            with self.subTest(stamp=stamp):
                self.assertEqual(expected_settlement_date(stamp), expected)

    def test_extracts_only_sent_succeeded_capture_payloads_and_csv_round_trip(self):
        records = [capture(), capture('two', event_type='capture.response'),
                   capture('failed', status='failed'),
                   capture('request', event_type='authorization.requested'),
                   {'payload': capture()['payload'], 'outcome': 'failed'},
                   {'payload': {}, 'outcome': 'checkpoint'}]
        self.write_history('2026-11-26', records)
        result = self.run_extract('2026-11-28')
        self.assertEqual(result['rows'], 2)
        rows = self.read_csv('2026-11-26')
        self.assertEqual(list(rows[0]), ['payload', 'expected_settlement_date'])
        self.assertEqual(json.loads(rows[0]['payload']), records[0]['payload'])
        self.assertEqual(rows[0]['expected_settlement_date'], '2026-11-29')
        self.assertEqual(self.run_extract('2026-11-28')['files'], [])

    def test_refreshes_today_without_duplicates_then_finalizes_yesterday(self):
        self.write_history('2026-11-28', [capture()])
        self.run_extract('2026-11-28')
        self.write_history('2026-11-28', [capture(), capture('two')])
        self.run_extract('2026-11-28')
        self.assertEqual(len(self.read_csv('2026-11-28')), 2)
        self.write_history('2026-11-28', [capture(), capture('two'), capture('late')])
        self.write_history('2026-11-29', [capture('next')])
        result = self.run_extract('2026-11-29')
        self.assertEqual(len(result['files']), 2)
        self.assertEqual(len(self.read_csv('2026-11-28')), 3)
        checkpoint = json.loads((self.output / CHECKPOINT_NAME).read_text())
        self.assertEqual(checkpoint['sources'][str(self.history.resolve())],
                         {'last_file_date': '2026-11-29', 'complete': False})
        self.run_extract('2026-11-30')
        self.assertEqual(self.run_extract('2026-11-30')['files'], [])

    def test_failure_preserves_output_and_checkpoint_for_retry(self):
        self.write_history('2026-11-27', [capture()])
        self.run_extract('2026-11-27')
        checkpoint = (self.output / CHECKPOINT_NAME).read_bytes()
        output = self.read_csv('2026-11-27')
        self.write_history('2026-11-27', [capture(processor_event_time=None)])
        with self.assertRaisesRegex(ValueError, 'processor_event_time'):
            self.run_extract('2026-11-28')
        self.assertEqual((self.output / CHECKPOINT_NAME).read_bytes(), checkpoint)
        self.assertEqual(self.read_csv('2026-11-27'), output)
        self.assertEqual(list(self.output.glob('*.tmp')), [])
        self.write_history('2026-11-27', [capture()])
        self.assertEqual(self.run_extract('2026-11-28')['rows'], 1)

    def test_empty_matching_history_writes_header_and_advances_checkpoint(self):
        self.write_history('2026-11-27', [capture(status='failed')])
        self.assertEqual(self.run_extract('2026-11-28')['rows'], 0)
        self.assertEqual(self.read_csv('2026-11-27'), [])
        self.assertEqual(self.run_extract('2026-11-28')['files'], [])

    def test_each_action_only_runs_and_retries_its_own_reports(self):
        from contextlib import ExitStack
        from BatchFilesCreation.worker import BatchGenerationWorker
        for operation, calls, folders in [
            ('settlement', ['extract_succeeded_capture_results', 'extract_succeeded_refund_results',
                            'generate_settlement_files'], ('settlements',)),
            ('payout', ['generate_payout_files', 'generate_payout_allocations'], ('payouts', 'payout_allocations')),
            ('bank_statement', ['generate_bank_statements'], ('bank_statement',)),
        ]:
            with self.subTest(operation=operation), ExitStack() as stack:
                track = Mock()
                store = Mock()
                worker = BatchGenerationWorker(operation, self.history, store)
                results, errors = [], []
                worker.succeeded.connect(results.append)
                worker.failed.connect(errors.append)
                for name in ('extract_succeeded_capture_results', 'extract_succeeded_refund_results',
                             'generate_settlement_files', 'generate_payout_files',
                             'generate_payout_allocations', 'generate_bank_statements'):
                    value = {'files': [], 'rows': 0} if name.startswith('extract_') else []
                    method = stack.enter_context(patch('BatchFilesCreation.worker.' + name, return_value=value))
                    track.attach_mock(method, name)
                retry = stack.enter_context(patch('BatchFilesCreation.worker.ReportUploads.retry_pending'))
                stack.enter_context(patch('BatchFilesCreation.worker.report_container'))
                worker.run()
                self.assertEqual(errors, [])
                self.assertEqual(len(results), 1)
                self.assertEqual([name for name, _, _ in track.mock_calls], calls)
                retry.assert_called_once_with(folders)
                self.assertEqual(store.flush.call_count, int(operation == 'settlement'))


if __name__ == '__main__':
    unittest.main()
