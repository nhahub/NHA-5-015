from PySide6.QtCore import Signal
from pathlib import Path
from PySide6.QtWidgets import QWidget, QVBoxLayout, QFormLayout, QGroupBox, QComboBox
from .widgets import DirectoryInput, button, note, scroll


class SettingsPage(QWidget):
    changed = Signal()

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        content = QWidget()
        cl = QVBoxLayout(content)
        integration = QGroupBox("Event Hubs publishing")
        form = QFormLayout(integration)
        form.addRow("Connection settings", note("EVENTHUB_CONNECTION_STRING is loaded from python_paylens_GUI/.env. Messages use the existing Event Hubs sender and its auth_req hub. Connection is checked when sending."))
        cl.addWidget(integration)
        history = QGroupBox('Event history files')
        hf = QFormLayout(history)
        self.history_dir = DirectoryInput(str(Path(__file__).resolve().parents[1] / 'history'))
        hf.addRow('History directory', self.history_dir)
        hf.addRow(note('Stack and streaming results are saved automatically to event_history_YYYY-MM-DD.json, using the local dispatch date. Apply session preferences to change the directory.'))
        cl.addWidget(history)
        persistence = QGroupBox("Export preferences • in memory only")
        pf = QFormLayout(persistence)
        self.json_indent = QComboBox()
        self.json_indent.addItems(["2 spaces", "4 spaces"])
        self.output_dir = DirectoryInput("output")
        pf.addRow("Stack JSON output directory", self.output_dir)
        pf.addRow("JSON export indentation", self.json_indent)
        pf.addRow("Theme", note("PayLens Navy / Teal • light workspace"))
        pf.addRow(button("Apply session preferences", self.changed.emit, True))
        cl.addWidget(persistence)

        cl.addStretch()
        layout.addWidget(scroll(content))

    def values(self):
        return dict(output_dir=self.output_dir.edit.text(),
                    history_dir=self.history_dir.edit.text(),
                    json_indent=2 if not self.json_indent.currentIndex() else 4)
