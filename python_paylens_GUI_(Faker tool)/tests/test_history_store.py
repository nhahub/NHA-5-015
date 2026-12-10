import json
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from paylens_ui.history_store import HistoryStore


class HistoryStoreTests(unittest.TestCase):
    def test_same_day_sources_restart_and_midnight_rollover(self):
        with TemporaryDirectory() as folder:
            errors = []
            start = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
            records = [dict(dispatched_at=(start + timedelta(hours=hour)).isoformat(),
                            stream=stream, payload={'event_id': str(hour)})
                       for hour, stream in [(0, False), (18, True), (23.999, False), (24, True)]]
            store = HistoryStore(errors.append)
            for record in records:
                store.record(folder, record)
            store.close()
            first = Path(folder) / f'event_history_{start.date()}.json'
            second = Path(folder) / f'event_history_{(start + timedelta(days=1)).date()}.json'
            self.assertEqual(json.loads(first.read_text()), records[:3])
            self.assertEqual(json.loads(second.read_text()), records[3:])
            reopened = HistoryStore(errors.append)
            reopened.record(folder, records[0])
            reopened.close()
            self.assertEqual(json.loads(first.read_text()), records[:3] + records[:1])
            self.assertEqual(errors, [])

    def test_existing_invalid_file_is_not_overwritten(self):
        with TemporaryDirectory() as folder:
            sent = datetime.now().astimezone()
            target = Path(folder) / f'event_history_{sent.date()}.json'
            target.write_text('invalid history')
            errors = []
            store = HistoryStore(errors.append)
            store.record(folder, {'dispatched_at': sent.isoformat(), 'payload': {}})
            store.close()
            self.assertEqual(target.read_text(), 'invalid history')
            self.assertEqual(len(errors), 1)

    def test_folder_change_routes_subsequent_records(self):
        with TemporaryDirectory() as folder:
            errors = []
            store = HistoryStore(errors.append)
            record = {'dispatched_at': datetime.now().astimezone().isoformat(), 'payload': {'text': 'تجربة'}}
            for name in ('first', 'second'):
                store.record(Path(folder) / name, record)
            store.close()
            for name in ('first', 'second'):
                files = list((Path(folder) / name).glob('*.json'))
                self.assertEqual(len(files), 1)
                self.assertEqual(json.loads(files[0].read_text(encoding='utf-8')), [record])
            self.assertEqual(errors, [])
