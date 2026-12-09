"""Generate batch CSVs off the UI thread."""
from PySide6.QtCore import QObject, Signal, Slot
from .bank_statement_generator import generate_bank_statements
from .fitch_succeeded_capture_results import extract_succeeded_capture_results
from .payouts_file_generator import generate_payout_files
from .payout_allocations_generator import generate_payout_allocations
from .report_uploads import ReportUploads, report_container
from .settlement_file_generator import generate_settlement_files
from .succeeded_refund_results import extract_succeeded_refund_results


REPORT_FOLDERS = {'settlement': ('settlements',), 'payout': ('payouts', 'payout_allocations'),
                  'bank_statement': ('bank_statement',)}


class BatchGenerationWorker(QObject):
    succeeded = Signal(object)
    failed = Signal(str)
    finished = Signal()

    def __init__(self, operation, history_directory, history_store):
        super().__init__()
        self.operation = operation
        self.history_directory = history_directory
        self.history_store = history_store

    @Slot()
    def run(self):
        stage = 'Batch generation'
        try:
            folders = REPORT_FOLDERS[self.operation]
            result = {}
            if self.operation == 'settlement':
                stage = 'Capture CSV extraction'
                self.history_store.flush()
                from paylens_ui.history_store import _FILE_LOCK
                with _FILE_LOCK:
                    result.update(extract_succeeded_capture_results(self.history_directory))
                stage = 'Refund CSV extraction'
                result['refund_extract'] = extract_succeeded_refund_results(self.history_directory)
            stage = 'Azure report upload'
            with report_container() as container:
                uploads = ReportUploads(container)
                uploads.retry_pending(folders)
                if self.operation == 'settlement':
                    stage = 'Settlement CSV generation'
                    result['settlement_reports'] = generate_settlement_files(on_written=uploads.report_written)
                elif self.operation == 'payout':
                    stage = 'Payout CSV generation'
                    result['payout_reports'] = generate_payout_files(on_written=uploads.report_written)
                    stage = 'Payout allocation CSV generation'
                    result['allocation_reports'] = generate_payout_allocations(on_written=uploads.report_written)
                else:
                    stage = 'Bank statement CSV generation'
                    result['bank_statements'] = generate_bank_statements(on_written=uploads.report_written)
                result['uploaded'] = uploads.uploaded
                result['upload_errors'] = uploads.errors
            self.succeeded.emit(result)
        except Exception as exc:
            self.failed.emit(f'{stage} failed: {exc}')
        finally:
            self.finished.emit()
