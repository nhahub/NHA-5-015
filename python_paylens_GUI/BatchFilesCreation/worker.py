"""Generate the capture, settlement, payout, and bank CSVs off the UI thread."""
from PySide6.QtCore import QObject, Signal, Slot
from .bank_statement_generator import generate_bank_statements
from .fitch_succeeded_capture_results import extract_succeeded_capture_results
from .payouts_file_generator import generate_payout_files
from .report_uploads import ReportUploads, report_container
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
            stage = 'Azure report upload'
            with report_container() as container:
                uploads = ReportUploads(container)
                uploads.retry_pending()
                stage = 'Settlement CSV generation'
                result['settlement_reports'] = generate_settlement_files(on_written=uploads.report_written)
                stage = 'Payout CSV generation'
                result['payout_reports'] = generate_payout_files(on_written=uploads.report_written)
                stage = 'Bank statement CSV generation'
                result['bank_statements'] = generate_bank_statements(on_written=uploads.report_written)
                result['uploaded'] = uploads.uploaded
                result['upload_errors'] = uploads.errors
            self.succeeded.emit(result)
        except Exception as exc:
            self.failed.emit(f'{stage} failed: {exc}')
        finally:
            self.finished.emit()
