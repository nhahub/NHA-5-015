"""Generate batch CSV files from event history."""
from PySide6.QtCore import Signal, Qt
from PySide6.QtWidgets import QMessageBox, QVBoxLayout, QWidget

from BatchFilesCreation.fitch_succeeded_capture_results import OUTPUT_DIRECTORY
from .widgets import button, note, row


class BatchPage(QWidget):
    generation_requested = Signal(str)

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.buttons = {}
        for key, label in [('settlement', 'Generate settlement'), ('payout', 'Generate payout'),
                           ('bank_statement', 'Generate bank statement')]:
            self.buttons[key] = button(label, lambda checked=False, k=key: self.generate(k), True)
        layout.addWidget(row(*self.buttons.values()), alignment=Qt.AlignLeft)
        self.summary = note(f"CSV output folder: {OUTPUT_DIRECTORY}")
        layout.addWidget(self.summary)
        layout.addStretch()

    def set_running(self, running):
        for control in self.buttons.values():
            control.setEnabled(not running)

    def generate(self, operation):
        reports = {'settlement': 'settlements', 'payout': 'payouts and payout allocations',
                   'bank_statement': 'bank statements'}[operation]
        if QMessageBox.question(self, self.buttons[operation].text(),
                                f"Generate {reports} locally and upload new or changed reports to Azure?") == QMessageBox.Yes:
            self.generation_requested.emit(operation)
