"""Non-modal update panel. No remote text is rendered as rich text."""
from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QDialog, QFileDialog, QHBoxLayout, QLabel,
                               QProgressBar, QPushButton, QVBoxLayout)
import time

from updates import DAY, RELEASES, VERSION, Transfer, program_folder
import installer


class UpdatePanel(QDialog):
    restart = Signal()
    preferences = Signal()
    available = Signal(str)

    def __init__(self, config, schedule):
        super().__init__()
        self.setWindowTitle("Обновления Media Island")
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setFixedWidth(432)
        self.setStyleSheet("""
            QDialog { background: #17171e; }
            QLabel, QCheckBox { color: #ceceda; font: 10pt 'Segoe UI'; }
            QLabel#version { color: #ffb79f; font: 600 10pt 'Segoe UI'; }
            QLabel#title { color: #fcfcff; font: 600 15pt 'Segoe UI'; }
            QPushButton { color: white; background: #32323d; border: 0;
                          border-radius: 9px; padding: 9px 16px; font: 10pt 'Segoe UI'; }
            QPushButton:hover { background: #464654; }
            QPushButton#main { background: #ffb79f; color: #25171b; font-weight: 600; }
            QPushButton#main:hover { background: #ffcab6; }
            QPushButton:disabled { background: #393944; color: #aaaab5; }
            QProgressBar { background: #33333e; height: 6px; border-radius: 3px; }
            QProgressBar::chunk { background: #ffb79f; border-radius: 3px; }
        """)
        box = QVBoxLayout(self)
        box.setContentsMargins(25, 23, 25, 23)
        box.setSpacing(12)
        label = QLabel("Media Island    /    " + VERSION)
        label.setObjectName("version")
        box.addWidget(label)
        self.title = QLabel()
        self.title.setObjectName("title")
        self.note = QLabel()
        for item in (self.title, self.note):
            item.setTextFormat(Qt.TextFormat.PlainText)
            item.setWordWrap(True)
            box.addWidget(item)
        self.note.setMinimumHeight(44)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        box.addWidget(self.progress)
        self.auto = QCheckBox("Проверять раз в день")
        self.auto.setChecked(config.get("check_updates", True) is not False)
        self.auto.toggled.connect(self.auto_changed)
        box.addWidget(self.auto)
        box.addSpacing(6)
        row = QHBoxLayout()
        page = QPushButton("На GitHub")
        page.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(RELEASES)))
        row.addWidget(page)
        row.addStretch()
        self.action = QPushButton()
        self.action.setObjectName("main")
        self.action.clicked.connect(self.act)
        row.addWidget(self.action)
        box.addLayout(row)
        for button in (page, self.action):
            button.setAutoDefault(False)

        self.job = self.release = self.saved = None
        self.background = False
        self.mode = ""
        self.last = config.get("last_update_check", 0)
        if type(self.last) is not int or not 0 <= self.last <= time.time():
            self.last = 0
        self.poller = QTimer(self)
        self.poller.setInterval(120)
        self.poller.timeout.connect(self.poll)
        self.schedule = QTimer(self)
        self.schedule.timeout.connect(self.due)
        if schedule:
            self.schedule.start(15000)

    def auto_changed(self):
        self.preferences.emit()
        if self.auto.isChecked() and self.schedule.isActive():
            self.schedule.start(15000)

    def due(self):
        self.schedule.start(3600000)
        if (self.auto.isChecked() and not self.job and not self.isVisible()
                and time.time() - self.last >= DAY):
            self.check(background=True)

    def state(self, mode, title, note, button):
        self.mode = mode
        self.title.setText(title)
        self.note.setText(note)
        self.note.setFixedHeight(max(44, self.note.heightForWidth(self.width() - 50) + 6))
        self.progress.setVisible(mode in ("checking", "loading", "cancelling"))
        self.action.setText(button)
        self.action.setEnabled(mode not in ("cancelling", "installing"))
        self.adjustSize()

    def open_panel(self):
        self.background = False
        if not self.job:
            if self.release and not self.saved:
                self.offer()
            else:
                self.check()
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def check(self, background=False):
        if self.job:
            return
        self.background = background
        self.release = self.saved = None
        self.progress.setRange(0, 0)
        self.state("checking", "Проверяем обновления…", "Ищем свежую версию на GitHub.", "Отмена")
        self.job = Transfer()
        self.job.start()
        self.poller.start()

    def offer(self):
        if installer.installed():
            self.state("offer", "Доступна версия " + self.release.version,
                       f"Скачаем {self.release.size / 1048576:.1f} МБ, проверим файлы и перезапустим "
                       "плеер. Ваши настройки сохранятся.", "Обновить")
            return
        self.state("offer", "Доступна версия " + self.release.version,
                   "Скачаем ZIP для Windows и сверим его с данными GitHub. "
                   "Плеер продолжит работать.", f"Скачать · {self.release.size / 1048576:.1f} МБ")

    def start_download(self, folder):
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.state("loading", "Скачиваем обновление", "Подключаемся к GitHub…", "Отмена")
        self.job = Transfer()
        self.job.start(self.release, folder, install=installer.installed())
        self.poller.start()

    def act(self):
        if self.job:
            self.job.cancel.set()
            self.state("cancelling", "Отменяем…", "Завершаем запрос.", "Отмена")
        elif self.mode == "saved":
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.saved.parent)))
        elif self.mode == "offer":
            self.start_download(program_folder() / "Updates")
        elif self.mode == "folder":
            folder = QFileDialog.getExistingDirectory(self, "Куда сохранить обновление?")
            if folder:
                self.start_download(folder)
        elif self.mode == "current":
            self.accept()
        else:
            self.check()

    def poll(self):
        result = self.job.result
        if result is None:
            if self.mode == "loading" and self.job.phase == "verify":
                self.title.setText("Готовим обновление")
                self.note.setText("Проверяем файлы и сохраняем предыдущую версию.")
            elif self.mode == "loading":
                n, total = self.job.received, self.release.size
                self.progress.setValue(round(100 * n / total))
                self.note.setText(f"{n / 1048576:.1f} из {total / 1048576:.1f} МБ")
            return
        self.poller.stop()
        cancelled = self.job.cancel.is_set()
        self.job = None
        kind, data = result
        if kind == "prepared":
            if cancelled or not installer.commit(data):
                import threading
                threading.Thread(target=installer.cancel_prepared, args=(data,), daemon=True).start()
                if cancelled:
                    self.offer()
                else:
                    self.state("error", "Не удалось обновить", "Текущая версия работает.", "Повторить")
                return
            self.state("installing", "Перезапускаем плеер", "Устанавливаем обновление…", "Обновляем…")
            self.restart.emit()
        elif kind == "checked":
            self.last = int(time.time())
            self.preferences.emit()
            self.release = data
            if data:
                self.offer()
            else:
                self.state("current", "Установлена последняя версия",
                           "Новых стабильных выпусков на GitHub пока нет.", "Готово")
            if not self.background or self.auto.isChecked():
                self.available.emit(data.version if data else "")
        elif kind == "saved":
            self.saved = data
            directory = self.note.fontMetrics().elidedText(
                str(data.parent), Qt.TextElideMode.ElideMiddle, self.width() - 60)
            self.state("saved", "Архив скачан и проверен",
                       "Закройте плеер через «Выход» в трее, распакуйте архив и замените "
                       "MediaIsland.exe в старой папке.\n\n" + directory, "Открыть папку")
            self.available.emit("")
        elif kind == "folder":
            self.state("folder", "Нужна другая папка", data, "Выбрать папку")
        elif kind == "cancelled":
            if self.release:
                self.offer()
            else:
                self.reject()
        else:
            self.state("error", "Не получилось", data, "Повторить")

    def reject(self):
        if self.job and not self.background:
            self.job.cancel.set()
        super().reject()

    def shutdown(self):
        self.poller.stop()
        self.schedule.stop()
        if self.job:
            self.job.cancel.set()
        self.hide()
