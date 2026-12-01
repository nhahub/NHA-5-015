"""Editable batch previews and capture-result CSV generation."""
from BatchFilesCreation.fitch_succeeded_capture_results import OUTPUT_DIRECTORY
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QGroupBox, QTabWidget,
    QCheckBox, QLabel, QDialog, QDialogButtonBox)
from .domain import CSV_SCHEMAS, csv_rows, snapshot
from .widgets import RecordsModel, RecordTable, JsonView, button, row, note, scroll


class DatasetTab(QWidget):
    def __init__(self, name, columns, rows):
        super().__init__()
        self.name, self.columns = name, columns
        layout = QVBoxLayout(self)
        self.enabled = QCheckBox("Include this dataset")
        self.enabled.setChecked(True)
        self.filename = QLabel(name)
        layout.addWidget(row(self.enabled, self.filename))
        self.state = note("")
        self.state.hide()
        layout.addWidget(self.state)
        self.model = RecordsModel([(key, key, hint) for key, hint in columns], snapshot(rows), editable=True)
        self.table = RecordTable(self.model)
        layout.addWidget(self.table, 1)
        self.row_count = note("")
        layout.addWidget(row(self.row_count, button("Add sample row", self.add_row),
                             button("Duplicate selected", self.duplicate_rows),
                             button("Delete selected rows", self.delete_rows)))
        self.table.model().dataChanged.connect(self.update_count)
        self.table.verticalHeader().setToolTip("* marks a manually modified row. Enter <null> for null; empty cells stay empty strings.")
        notes = "\n".join(f"{i+1}. {key} — {hint}" for i, (key, hint) in enumerate(columns))
        self.column_notes = note(notes)
        self.column_notes.setTextInteractionFlags(Qt.TextSelectableByMouse)
        info = QGroupBox("Ordered columns and known contract notes")
        il = QVBoxLayout(info)
        il.addWidget(self.column_notes)
        layout.addWidget(info)
        self.update_count()

    def update_count(self, *_):
        self.row_count.setText(f"{len(self.model.records)} sample rows • {len(self.model.modified)} modified • <null> = null")

    def set_state(self, message):
        self.state.setText(message)
        self.state.setVisible(bool(message))

    def add_row(self):
        if len(self.model.records) >= 100:
            self.set_state("Preview is bounded to 100 sample rows; generation scale is configured in Settings.")
            return
        self.model.records.append({key: "" for key, _ in self.columns})
        self.model.modified.add(len(self.model.records) - 1)
        self.model.refresh()
        self.update_count()

    def delete_rows(self):
        for i in reversed(self.table.selected_rows()):
            del self.model.records[i]
        self.model.modified = set(range(len(self.model.records)))
        self.model.refresh()
        self.update_count()

    def duplicate_rows(self):
        selected = self.table.selected_rows()
        if not selected:
            self.set_state("Select a row to duplicate.")
            return
        if len(self.model.records) + len(selected) > 100:
            self.set_state("Preview is bounded to 100 sample rows; generation scale is configured in Settings.")
            return
        copies = [snapshot(self.model.records[index]) for index in selected]
        first = len(self.model.records)
        self.model.records.extend(copies)
        self.model.modified.update(range(first, first + len(copies)))
        self.model.refresh()
        self.set_state("")
        self.update_count()

    def config(self, null_text="", header=True):
        return dict(dataset=self.name, enabled=self.enabled.isChecked(), filename=self.filename.text(), null=null_text, header=header,
                    sample_rows=snapshot(self.model.records))


class BatchPage(QWidget):
    def __init__(self, hooks):
        super().__init__()
        self.hooks = hooks
        self.approximate_scale, self.generation_seed = "1000", "42"
        self.output_directory = "output"
        self.delimiter_value, self.encoding_value = ",", "UTF-8"
        self.null_value, self.include_headers = "", True
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.tabs = QTabWidget()
        self.datasets = []
        rows = csv_rows()
        for (name, columns), title in zip(CSV_SCHEMAS.items(), ["Settlement", "Payouts", "Allocations", "Bank statement", "Capture Ledger • INTERNAL"]):
            tab = DatasetTab(name, columns, rows[name])
            self.datasets.append(tab)
            self.tabs.addTab(scroll(tab), title)
        layout.addWidget(self.tabs, 1)
        self.summary = note("")
        layout.addWidget(self.summary)
        self.generate_button = button("Generate selected files…", self.generate, True)
        layout.addWidget(row(self.generate_button,
                             button("Export all five…", self.export_all)))
        for tab in self.datasets:
            tab.filename.setText(tab.name.replace("ACCOUNT", "<account>").replace("DATE", "<date>"))
        for tab in self.datasets:
            tab.enabled.toggled.connect(self.update_summary)
        self.update_summary()

    def apply_settings(self, values):
        self.approximate_scale = values["approximate_scale"]
        self.generation_seed = values["seed"]
        self.output_directory = values["output_dir"]
        self.delimiter_value = values["delimiter"]
        self.encoding_value = values["encoding"]
        self.null_value = values["null"]
        self.include_headers = values["headers"]
        self.update_summary()

    def update_summary(self, *_):
        self.summary.setText(f"{sum(t.enabled.isChecked() for t in self.datasets)} / 5 datasets selected • previews contain a few rows only • output: {self.output_directory}")

    def config(self, all_files=False):
        return dict(approximate_scale=self.approximate_scale, seed=self.generation_seed, output_directory=self.output_directory,
                    delimiter=self.delimiter_value, encoding=self.encoding_value,
                    files=[t.config(self.null_value, self.include_headers) for t in self.datasets if all_files or t.enabled.isChecked()])

    def confirm(self, title, config):
        if not config["files"]:
            self.hooks.feedback.emit("Select at least one dataset.")
            return False
        if not config["approximate_scale"].isdigit():
            self.hooks.feedback.emit("Approximate scale must be a nonnegative integer.")
            return False
        dialog = QDialog(self)
        generating = title == 'Generate selected files'
        dialog.setWindowTitle(title if generating else title + " • SIMULATED")
        dialog.resize(750, 650)
        layout = QVBoxLayout(dialog)
        layout.addWidget(note(
            f'Extract succeeded captures from the history directory, then look up processor accounts in SQL '
            f'and generate settlement reports. Both sets of CSVs are saved in {OUTPUT_DIRECTORY}.' if generating else
            "Review intended files, generation scale, and sample rows. Only a mock hook runs; no files are generated or saved."))
        view = JsonView()
        view.set_payload(config)
        layout.addWidget(view)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        return dialog.exec() == QDialog.Accepted

    def generate(self):
        config = self.config()
        if self.confirm("Generate selected files", config):
            self.hooks.request_generate_batch_files.emit(config)

    def export_all(self):
        config = self.config(all_files=True)
        if self.confirm("Export all five", config):
            self.hooks.export_dialog("CSV configurations and previews", config["files"], config)
