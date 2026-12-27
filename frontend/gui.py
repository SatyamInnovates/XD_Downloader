import os
import re
import sys
import threading
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QStatusBar,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from filenames import validate_url
from limiter import parse_speed_limit
from manager import ACTIVE_STATUSES, DownloadManager


def clean_pasted_url(text):
    text = text.strip()
    md_match = re.fullmatch(r"\[[^\]]*\]\((https?://\S+?)\)", text)
    if md_match:
        text = md_match.group(1)

    text = text.strip("<>\"' ")
    extra = text.count(")") - text.count("(")
    if extra > 0:
        trailing = len(text) - len(text.rstrip(")"))
        if trailing:
            text = text[:-min(extra,trailing)]
    return text


def format_bytes(num_bytes):
    if not num_bytes:
        return "0 B"
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024



class AddDownloadDialog(QDialog):
    def __init__(self,parent=None,default_dir=None):
        super().__init__(parent)
        self.setWindowTitle("Add Download")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText("url here")
        clip = clean_pasted_url(QApplication.clipboard().text())
        if clip.lower().startswith(("http://","https://")):
            self.url_input.setText(clip)
        form.addRow("URL:",self.url_input)

        downloads_dir = os.path.expanduser("~/Downloads")
        initial_dir = default_dir or (downloads_dir if os.path.isdir(downloads_dir) else ".")

        folder_row = QHBoxLayout()
        self.dir_input = QLineEdit(initial_dir)
        browse_btn = QPushButton("Browse...")
        browse_btn.clicked.connect(self._browse_folder)
        folder_row.addWidget(self.dir_input)
        folder_row.addWidget(browse_btn)
        form.addRow("Save to:", folder_row)

        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("leave blank to auto-detect")
        form.addRow("Filename:",self.name_input)

        self.workers_input = QSpinBox()
        self.workers_input.setRange(1, 16)
        self.workers_input.setValue(4)
        form.addRow("Workers:",self.workers_input)

        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


    def _browse_folder(self):
        picker = QFileDialog(self, "Select Download Destination")
        picker.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        picker.setOption(QFileDialog.Option.DontUseNativeDialog)
        picker.setFileMode(QFileDialog.FileMode.Directory)
        picker.setOption(QFileDialog.Option.ShowDirsOnly)
        picker.setDirectory(self.dir_input.text() or ".")
        picker.fileSelected.connect(self.dir_input.setText)
        picker.open()

    def _validate_and_accept(self):
        try:
            url = validate_url(clean_pasted_url(self.url_input.text()))
        except ValueError:
            QMessageBox.warning(self, "Invalid URL", "Enter a valid http:// or https:// URL.")
            return
        self.url_input.setText(url)
        self.accept()

    def get_data(self):
        return (
            self.url_input.text().strip(),
            self.dir_input.text().strip() or ".",
            self.name_input.text().strip() or None,
            self.workers_input.value()
        )
    
    

class MainWindow(QMainWindow):
    add_failed = Signal(str)
    def __init__(self):
        super().__init__()
        self.setWindowTitle("XD Downloader")
        self.resize(900,520)
        self.manager = DownloadManager()

        self._build_ui()
        self._connect_signals()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh_table)
        self.timer.start(300)
        self.refresh_table()




    def _build_ui(self):
            central = QWidget()
            self.setCentralWidget(central)
            main_layout = QVBoxLayout(central)

            toolbar = QHBoxLayout()

            self.add_btn = QPushButton("＋ Add URL")
            self.pause_btn = QPushButton("⏸")
            self.resume_btn = QPushButton("▶")
            self.remove_btn = QPushButton("X")

            toolbar.addWidget(self.add_btn)
            toolbar.addWidget(self.pause_btn)
            toolbar.addWidget(self.resume_btn)
            toolbar.addWidget(self.remove_btn)
            toolbar.addStretch()

            toolbar.addWidget(QLabel("Speed Limit:"))
            self.speed_input = QLineEdit()
            self.speed_input.setPlaceholderText("blank = unlimited")
            self.speed_input.setFixedWidth(190)
            self.apply_speed_btn = QPushButton("Apply")

            toolbar.addWidget(self.speed_input)
            toolbar.addWidget(self.apply_speed_btn)
            main_layout.addLayout(toolbar)


            self.table = QTableWidget(0,5)
            self.table.setHorizontalHeaderLabels(
                ["Filename","Size","Progress","Speed","Status"]

            )

            self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            self.table.verticalHeader().setVisible(False)
            self.table.setAlternatingRowColors(True)

            header = self.table.horizontalHeader()
            header.setSectionResizeMode(0,QHeaderView.ResizeMode.Stretch)
            for col in (1,2,3,4):
                header.setSectionResizeMode(col,QHeaderView.ResizeMode.ResizeToContents)
            header.setMinimumSectionSize(112)

            main_layout.addWidget(self.table)

            status_bar = QStatusBar()
            self.setStatusBar(status_bar)
            self.status_label = QLabel("Active: 0 | Total Speed: 0.0 KB/s")
            self.status_label.setAlignment(Qt.AlignmentFlag.AlignLeft)
            status_bar.addWidget(self.status_label)


    def _connect_signals(self):
            self.add_btn.clicked.connect(self._on_add)
            self.add_failed.connect(self._show_add_error)
            self.pause_btn.clicked.connect(self._on_pause)
            self.resume_btn.clicked.connect(self._on_resume)
            self.remove_btn.clicked.connect(self.on_remove)
            self.apply_speed_btn.clicked.connect(self._on_apply_speed)
            self.speed_input.returnPressed.connect(self._on_apply_speed)

    def _find_row(self, task_id):
            for row in range(self.table.rowCount()):
                item = self.table.item(row, 0)
                if item and item.data(Qt.ItemDataRole.UserRole) == task_id:
                    return row
            return -1


    def _selected_task_id(self):
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        return item.data(Qt.ItemDataRole.UserRole) if item else None


    def refresh_table(self):
        rows = self.manager.get_all_status()
        live_ids = {r["id"] for r in rows}

        for row in range(self.table.rowCount() - 1, -1, -1):
            item = self.table.item(row, 0)
            if item and item.data(Qt.ItemDataRole.UserRole) not in live_ids:
                self.table.removeRow(row)

        active_count = 0
        total_speed = 0.0

        for data in rows:
            task_id = data["id"]
            row = self._find_row(task_id)

            if row == -1:
                row = self.table.rowCount()
                self.table.insertRow(row)
                name_item  = QTableWidgetItem(data['filename'])
                name_item.setData(Qt.ItemDataRole.UserRole,task_id)
                self.table.setItem(row,0,name_item)
                self.table.setItem(row,1,QTableWidgetItem())


                bar = QProgressBar()
                bar.setRange(0, 100)
                bar.setTextVisible(True)
                self.table.setCellWidget(row, 2, bar)

                self.table.setItem(row, 3, QTableWidgetItem())
                self.table.setItem(row, 4, QTableWidgetItem())

            done, total = data["done"], data["total"]
            if total > 0:
                size_text = f"{format_bytes(done)} / {format_bytes(total)}"
            elif done > 0:
                size_text = f"{format_bytes(done)} / ?"
            else:
                size_text = "—"

            speed = data["speed"]
            speed_text = f"{format_bytes(speed)}/s" if speed > 0 else "-"
            status = data["status"]
            status_text = f"error: {data['error']}" if status == "error" and data["error"] else status

            self.table.item(row, 0).setText(data["filename"])
            self.table.item(row, 1).setText(size_text)
            self.table.cellWidget(row, 2).setValue(int(data["percent"]))
            self.table.item(row, 3).setText(speed_text)
            self.table.item(row, 4).setText(status_text)

            if status in ACTIVE_STATUSES:
                active_count += 1
                total_speed += speed

        self.status_label.setText(
            f"Active: {active_count} | Total Speed: {format_bytes(total_speed)}/s"
        )

    def _on_add(self):
        dialog = AddDownloadDialog(self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.accepted.connect(lambda: self._start_download(*dialog.get_data()))
        dialog.open()
        

    def _start_download(self, url, output_dir, filename, workers):
        def worker():
            try:
                self.manager.add(
                    url,
                    output_dir=output_dir,
                    filename=filename,
                    workers=workers,
                )
            except Exception as exc:
                self.add_failed.emit(str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _show_add_error(self, message):
        QMessageBox.critical(self, "Failed to Add Download", message)



    def _on_pause(self):
        task_id = self._selected_task_id()
        if task_id:
            self.manager.pause(task_id)
            self.refresh_table()

    def _on_resume(self):
        task_id = self._selected_task_id()
        if task_id:
            self.manager.resume(task_id)
            self.refresh_table()

    def on_remove(self):
        task_id = self._selected_task_id()
        if not task_id:
            return

        reply = QMessageBox.question(self,"Remove Download?","Also delete downloaded files from disk?",
                                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,)
        if reply == QMessageBox.StandardButton.Cancel:
            return

        delete_files = reply == QMessageBox.StandardButton.Yes
        try:
            self.manager.remove(task_id, delete_files=delete_files)
        except OSError as exc:
            QMessageBox.warning(self,"Remove failed",str(exc))
        self.refresh_table()

    def _on_apply_speed(self):
        text = self.speed_input.text().strip()
        try:
            limit = parse_speed_limit(text) if text else None
            self.manager.set_global_speed_limit(limit)
        except ValueError:
            QMessageBox.warning(
                self, "Invalid Speed Limit", "Use formats like 500KB, 2MB, or leave blank."
            )

    def closeEvent(self, event):
        self.timer.stop()
        self.manager.pause_all(wait=True)
        event.accept()  
            
def main():
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())




if __name__ == "__main__":
    main()
