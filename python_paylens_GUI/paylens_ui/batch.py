"""Generate batch CSV files from event history."""
from PySide6.QtCore import Signal, Qt
from PySide6.QtWidgets import QMessageBox, QVBoxLayout, QWidget

from BatchFilesCreation.fitch_succeeded_capture_results import OUTPUT_DIRECTORY
from .widgets import button, note


class BatchPage(QWidget):
    generation_requested = Signal()

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.generate_button = button("Generate files", self.generate, True)
        layout.addWidget(self.generate_button, alignment=Qt.AlignLeft)
        self.summary = note(f"CSV output folder: {OUTPUT_DIRECTORY}")
        layout.addWidget(self.summary)
        layout.addStretch()

    def generate(self):
        if QMessageBox.question(self, "Generate files",
                                "Generate local CSVs and upload new or updated settlements, payouts, "
                                "and bank statements to bronzedl/batchfilesdl?") == QMessageBox.Yes:
            self.generation_requested.emit()
