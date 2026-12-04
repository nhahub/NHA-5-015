"""Serialize daily history writes off the UI thread as ordinary JSON arrays."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from threading import Lock


_FILE_LOCK = Lock()


class HistoryStore:
    def __init__(self, on_error):
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='HistoryWriter')
        self._on_error = on_error
        self._validated = set()

    def record(self, directory, record):
        # Use send time, rather than payload event_time or when the writer runs.
        date = datetime.fromisoformat(record['dispatched_at'].replace('Z', '+00:00')).astimezone().date()
        path = Path(directory).expanduser().resolve() / f'event_history_{date.isoformat()}.json'
        encoded = json.dumps(record, ensure_ascii=False, indent=2).encode('utf-8')
        self._executor.submit(self._save, path, encoded)

    def _save(self, path, encoded):
        try:
            with _FILE_LOCK:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open('a+b') as file:
                    file.seek(0, 2)
                    size = file.tell()
                    if not size:
                        file.write(b'[]\n')
                        file.flush()
                    if path not in self._validated:
                        file.seek(0)
                        if not isinstance(json.loads(file.read()), list):
                            raise ValueError('History file must contain a JSON array')
                        self._validated.add(path)
                # Append immediately before the closing bracket, without
                # reading/rebuilding a growing day's history for every event.
                with path.open('r+b') as file:
                    file.seek(0, 2)
                    end = file.tell()
                    while end:
                        end -= 1
                        file.seek(end)
                        if file.read(1) not in b' \t\r\n':
                            break
                    file.seek(end)
                    if file.read(1) != b']':
                        raise ValueError('History file has no closing array bracket')
                    position = end
                    while position:
                        position -= 1
                        file.seek(position)
                        previous = file.read(1)
                        if previous not in b' \t\r\n':
                            break
                    file.seek(end)
                    file.write((b'' if previous == b'[' else b',') + b'\n' + encoded + b'\n]\n')
                    file.truncate()
        except Exception as exc:
            self._on_error(f'Could not save event history to {path}: {exc}')

    def flush(self):
        self._executor.submit(lambda: None).result()

    def close(self):
        self._executor.shutdown(wait=True)
