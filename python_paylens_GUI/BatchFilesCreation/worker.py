"""Run capture extraction and settlement generation off the UI thread."""
from PySide6.QtCore import QObject, Signal, Slot
from .fitch_succeeded_capture_results import extract_succeeded_capture_results
from .settlement_file_generator import generate_settlement_files


class CaptureExtractionWorker(QObject):
    succeeded = Signal(object)
    failed = Signal(str)
    finished = Signal()

    def __init__(self, history_directory, history_store):
        super().__init__()
        self.history_directory = history_directory
        self.history_store = history_store

    @Slot()
    def run(self):
        stage = 'Capture CSV extraction'
        try:
            self.history_store.flush()
            # Serialize the snapshot against active stack/stream history writes.
            from paylens_ui.history_store import _FILE_LOCK
            with _FILE_LOCK:
                result = extract_succeeded_capture_results(self.history_directory)
            stage = 'Settlement CSV generation'
            # Include previously extracted files so dates can span several history files
            # and a failed settlement stage can be retried after extraction checkpointed.
            result['settlement_reports'] = generate_settlement_files()
            self.succeeded.emit(result)
        except Exception as exc:
            self.failed.emit(f'{stage} failed: {exc}')
        finally:
            self.finished.emit()
