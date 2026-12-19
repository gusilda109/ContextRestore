from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime
from functools import partial
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, Qt, QStandardPaths, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont, QTextOption
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QFileDialog, QFormLayout, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit,
    QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QTabWidget, QVBoxLayout, QWidget,
)
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from .core import (
    FIELDS, UNSPECIFIED, ProjectError, Store, ai_checkpoint, ai_payload, api_url,
    safe_file, snapshot, template, validate_root,
)

STYLE = """
QWidget { color: #e9ebf2; font-size: 13px; }
QMainWindow, QDialog, QWidget#canvas, QWidget#page { background: #101117; }
QFrame#sidebar { background: #171922; border-right: 1px solid #292b38; }
QFrame#bar { border-bottom: 1px solid #292b38; }
QFrame#card, QFrame#empty { background: #181a24; border: 1px solid #2c2f40; border-radius: 12px; }
QFrame#next { background: #222044; border: 1px solid #4f4784; border-radius: 12px; }
QFrame#mark { background: #a697ff; border-radius: 8px; }
QLabel#markText { color: #18142e; font-weight: 800; font-size: 17px; }
QLabel#brand { font-size: 16px; font-weight: 750; }
QLabel#title { font-size: 33px; font-weight: 750; }
QLabel#section { font-size: 18px; font-weight: 700; }
QLabel#eyebrow { color: #a99cff; font-size: 11px; font-weight: 750; }
QLabel#muted { color: #a3a8ba; }
QLabel#feedback { color: #bbafff; }
QLabel#branch { background: #262340; color: #c5b9ff; border-radius: 6px; padding: 6px 10px; }
QPushButton { background: #232532; border: 1px solid #343747; border-radius: 7px;
              padding: 8px 13px; font-weight: 650; }
QPushButton:hover { background: #303347; }
QPushButton:focus, QLineEdit:focus, QPlainTextEdit:focus { border: 1px solid #a697ff; }
QPushButton:disabled { color: #777b8f; background: #1d1f29; border-color: #292b38; }
QPushButton#accent { color: #19152d; background: #b0a1ff; border-color: #b0a1ff; }
QPushButton#accent:hover { background: #c4b8ff; }
QPushButton#accent:disabled { color: #878198; background: #322e49; border-color: #41395d; }
QPushButton#nav { background: transparent; border-color: transparent; padding: 8px 14px; }
QPushButton#nav:hover { color: #c9beff; }
QPushButton#linkedFile { text-align: left; }
QPushButton#nav:checked { background: #292541; border-color: #3a335e; color: #d3c9ff; }
QListWidget, QLineEdit, QPlainTextEdit { background: #13151e; border: 1px solid #303344;
    border-radius: 7px; padding: 6px; selection-background-color: #4a4079; }
QListWidget#projects { background: transparent; border: none; padding: 0; outline: none; }
QListWidget::item { padding: 7px 8px; border-radius: 5px; }
QListWidget::item:hover { background: #242637; }
QListWidget::item:selected { background: #383151; color: #eeeaff; }
QScrollArea { border: none; background: transparent; }
QTabWidget::pane { border: 1px solid #303344; border-radius: 7px; top: -1px; }
QTabBar::tab { background: #202230; padding: 8px 12px; margin-right: 3px; border-radius: 5px; }
QTabBar::tab:selected { background: #383151; color: #ded5ff; }
QSplitter::handle { background: #282b38; }
"""


def label(value="", role="", wrap=False):
    item = QLabel(value)
    item.setTextFormat(Qt.TextFormat.PlainText)
    item.setObjectName(role)
    item.setWordWrap(wrap)
    return item


def button(value, action, role=""):
    item = QPushButton(value)
    item.setObjectName(role)
    item.clicked.connect(action)
    return item


def card(role="card"):
    frame = QFrame(objectName=role)
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(17, 15, 17, 15)
    layout.setSpacing(9)
    return frame, layout


def clear_layout(layout):
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().hide()
            item.widget().deleteLater()


def multiline(text="", height=68):
    widget = QPlainTextEdit(text)
    widget.setFixedHeight(height)
    widget.setTabChangesFocus(True)
    return widget


class TaskSignals(QObject):
    done = Signal(object, object)


class Task(QRunnable):
    def __init__(self, work):
        super().__init__()
        self.work = work
        self.signals = TaskSignals()

    def run(self):
        try:
            result = self.work()
        except Exception as exc:
            self.signals.done.emit(None, exc)
        else:
            self.signals.done.emit(result, None)


class RepoEvents(FileSystemEventHandler):
    def __init__(self, root, notify):
        self.root = Path(root).resolve()
        self.notify = notify

    def on_any_event(self, event):
        if event.event_type not in {"modified", "created", "deleted", "moved"}:
            return
        if event.is_directory and event.event_type == "modified":
            return
        for path in (event.src_path, getattr(event, "dest_path", "")):
            if not path:
                continue
            try:
                parts = Path(os.fsdecode(path)).relative_to(self.root).parts
            except ValueError:
                continue
            if not parts or (parts[0] == ".git" and parts[1:] not in (("HEAD",), ("index",))
                             and parts[1:2] != ("refs",)):
                continue
            self.notify()
            break


class Window(QMainWindow):
    fs_changed = Signal()

    def __init__(self, database):
        super().__init__()
        self.store = Store(database)
        self.project = None
        self.latest = None
        self.context = None
        self.observer = None
        self.pool = QThreadPool(self)
        self.tasks = set()
        self.pending_refresh = False
        self.refreshing = False
        self.finishing = False
        self.key = os.environ.get("CONTEXTRESTORE_API_KEY", "")
        self.timer = QTimer(self, singleShot=True, interval=800)
        self.timer.timeout.connect(self.refresh)
        self.fs_changed.connect(self.schedule_refresh)
        self.note_timer = QTimer(self, singleShot=True, interval=350)
        self.note_timer.timeout.connect(self.persist_notes)

        self.setWindowTitle("ContextRestore")
        self.setMinimumSize(820, 630)
        self.resize(1120, 780)
        base = QWidget(objectName="canvas")
        self.setCentralWidget(base)
        layout = QHBoxLayout(base)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.sidebar())
        right = QWidget()
        layout.addWidget(right, 1)
        body = QVBoxLayout(right)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self.toolbar())
        self.stack = QStackedWidget()
        self.stack.addWidget(self.welcome_page())
        self.stack.addWidget(self.workspace())
        body.addWidget(self.stack, 1)
        self.reload_projects()

    def sidebar(self):
        frame = QFrame(objectName="sidebar")
        frame.setFixedWidth(228)
        column = QVBoxLayout(frame)
        column.setContentsMargins(16, 20, 16, 14)
        column.setSpacing(13)
        brand = QHBoxLayout()
        mark = QFrame(objectName="mark")
        mark.setFixedSize(34, 34)
        box = QVBoxLayout(mark)
        box.setContentsMargins(0, 0, 0, 0)
        glyph = label("↺", "markText")
        glyph.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box.addWidget(glyph)
        brand.addWidget(mark)
        brand.addWidget(label("ContextRestore", "brand"), 1)
        column.addLayout(brand)
        column.addSpacing(15)
        column.addWidget(label("ПРОЕКТЫ", "eyebrow"))
        self.project_list = QListWidget(objectName="projects")
        self.project_list.currentItemChanged.connect(self.select_project)
        column.addWidget(self.project_list, 1)
        column.addWidget(button("＋  Подключить проект", self.add_project))
        column.addWidget(button("Настройки AI", self.settings))
        column.addWidget(label("Локальная рабочая область", "muted"))
        return frame

    def toolbar(self):
        frame = QFrame(objectName="bar")
        bar = QHBoxLayout(frame)
        bar.setContentsMargins(27, 11, 25, 11)
        self.nav_session = button("Сессия", lambda: self.show_view(0), "nav")
        self.nav_restore = button("Восстановить контекст", lambda: self.show_view(1), "nav")
        for navigation in (self.nav_session, self.nav_restore):
            navigation.setCheckable(True)
            bar.addWidget(navigation)
        bar.addStretch()
        self.finish_button = button("Закончить сессию", self.finish_session, "accent")
        bar.addWidget(self.finish_button)
        return frame

    def welcome_page(self):
        page = QWidget(objectName="page")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(34, 30, 34, 34)
        layout.addStretch()
        frame, content = card("empty")
        frame.setMaximumWidth(590)
        content.setContentsMargins(30, 27, 30, 29)
        content.addWidget(label("CONTEXTRESTORE", "eyebrow"))
        content.addWidget(label("Вернитесь к работе\nс того же места", "title", True))
        content.addWidget(label(
            "Подключите Git-проект, сохраните итог сессии и откройте его, когда вернётесь.",
            "muted", True))
        content.addSpacing(8)
        content.addWidget(button("Подключить Git-папку", self.add_project, "accent"),
                          alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(frame, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch()
        return page

    def workspace(self):
        page = QWidget(objectName="page")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(27, 21, 25, 12)
        layout.setSpacing(9)
        top = QHBoxLayout()
        self.title = label("", "title")
        self.title.setMinimumWidth(0)
        self.title.setWordWrap(True)
        top.addWidget(self.title, 1)
        self.branch = label("", "branch")
        top.addWidget(self.branch)
        layout.addLayout(top)
        self.path = label("", "muted")
        self.path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.path.setWordWrap(True)
        layout.addWidget(self.path)
        self.goal = label("", "muted", True)
        layout.addWidget(self.goal)
        self.feedback = label("", "feedback", True)
        layout.addWidget(self.feedback)
        self.views = QStackedWidget()
        self.views.addWidget(self.scroll(self.session_page()))
        self.views.addWidget(self.scroll(self.restore_page()))
        layout.addWidget(self.views, 1)
        return page

    @staticmethod
    def scroll(page):
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(page)
        return area

    def session_page(self):
        page = QWidget(objectName="page")
        vertical = QVBoxLayout(page)
        vertical.setContentsMargins(0, 1, 0, 12)
        vertical.setSpacing(13)
        frame, layout = card()
        header = QHBoxLayout()
        header.addWidget(label("Git-контекст", "section"), 1)
        self.refresh_button = button("Обновить", self.refresh)
        header.addWidget(self.refresh_button)
        layout.addLayout(header)
        self.summary = label("", "muted", True)
        layout.addWidget(self.summary)
        self.git_tabs = QTabWidget()
        self.file_list = QListWidget()
        self.file_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.file_list.itemDoubleClicked.connect(self.open_item)
        self.git_tabs.addTab(self.file_list, "Файлы")
        self.git_text = {}
        for key, title in (("diff", "Diff"), ("commits", "Коммиты"), ("docs", "README / TODO")):
            editor = QPlainTextEdit(readOnly=True)
            editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
            editor.setFont(QFont("Menlo"))
            self.git_text[key] = editor
            self.git_tabs.addTab(editor, title)
        self.git_tabs.setMinimumHeight(190)
        layout.addWidget(self.git_tabs)
        vertical.addWidget(frame, 1)

        notes_card, notes_layout = card()
        notes_layout.addWidget(label("Заметка о сессии", "section"))
        self.note_fields = {}
        form = QFormLayout()
        form.setVerticalSpacing(7)
        for key, title, placeholder in (
            ("stopped", FIELDS["stopped"], "Например, готова схема таблиц"),
            ("blocker", FIELDS["blocker"], "Например, ещё не решено, как мигрировать старые записи"),
            ("next", FIELDS["next"], "Например, написать тест миграции"),
            ("note", "Что ещё важно", "Цель сессии, проверенные варианты или детали изменений"),
        ):
            edit = QLineEdit()
            edit.setMaxLength(500)
            edit.setPlaceholderText(placeholder)
            edit.textChanged.connect(lambda: self.note_timer.start())
            self.note_fields[key] = edit
            form.addRow(label(title), edit)
        notes_layout.addLayout(form)
        vertical.addWidget(notes_card)
        return page

    def restore_page(self):
        page = QWidget(objectName="page")
        self.restore_layout = QVBoxLayout(page)
        self.restore_layout.setContentsMargins(0, 1, 0, 12)
        self.restore_layout.setSpacing(12)
        return page

    def render_restore(self):
        clear_layout(self.restore_layout)
        if not self.latest:
            frame, box = card("empty")
            box.addWidget(label("Сохранённых checkpoint пока нет", "section"))
            box.addWidget(label(
                "Завершите сессию и подтвердите черновик, чтобы здесь появился следующий шаг.",
                "muted", True))
            box.addWidget(button("Перейти к сессии", lambda: self.show_view(0)),
                          alignment=Qt.AlignmentFlag.AlignLeft)
            self.restore_layout.addWidget(frame)
        else:
            checkpoint = self.latest["checkpoint"]
            date = datetime.fromisoformat(self.latest["confirmed_at"]).astimezone().strftime("%d.%m.%Y  ·  %H:%M")
            self.restore_layout.addWidget(label(
                f"Checkpoint от {date}  ·  {self.latest['branch']}", "eyebrow", True))
            for key in ("next", "stopped", "changes", "blocker", "files"):
                frame, box = card("next" if key == "next" else "card")
                box.addWidget(label(FIELDS[key], "section"))
                value = checkpoint[key]
                if key == "files" and value:
                    for filename in value.splitlines():
                        file_button = button(filename, partial(self.open_path, filename), "linkedFile")
                        file_button.setToolTip(filename)
                        file_button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
                        box.addWidget(file_button)
                else:
                    text = label(value or UNSPECIFIED, wrap=True)
                    text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                    box.addWidget(text)
                self.restore_layout.addWidget(frame)
        self.restore_layout.addStretch()

    def reload_projects(self, selection=None):
        self.persist_notes()
        rows = self.store.projects()
        self.project_list.blockSignals(True)
        self.project_list.clear()
        selected = 0
        for index, row in enumerate(rows):
            item = QListWidgetItem("▱   " + row["name"])
            item.setData(Qt.ItemDataRole.UserRole, dict(row))
            item.setToolTip(row["root"])
            self.project_list.addItem(item)
            if row["id"] == selection:
                selected = index
        if rows:
            self.project_list.setCurrentRow(selected)
        self.project_list.blockSignals(False)
        self.select_project(self.project_list.currentItem())

    def select_project(self, item, _previous=None):
        self.persist_notes()
        self.stop_watcher()
        self.timer.stop()
        self.pending_refresh = False
        self.project = item.data(Qt.ItemDataRole.UserRole) if item else None
        self.latest = self.store.latest(self.project["id"]) if self.project else None
        self.context = None
        self.render_context()
        self.render_restore()
        self.stack.setCurrentIndex(int(self.project is not None))
        self.show_view(1 if self.latest else 0)
        self.update_actions()
        if not self.project:
            return
        self.title.setText(self.project["name"])
        self.path.setText(self.project["root"])
        self.goal.setText(self.project["goal"])
        self.goal.setVisible(bool(self.project["goal"]))
        for key, widget in self.note_fields.items():
            widget.blockSignals(True)
            widget.setText(json.loads(self.project["notes"]).get(key, ""))
            widget.blockSignals(False)
        self.feedback.clear()
        self.start_watcher()
        self.refresh()

    def show_view(self, index):
        self.views.setCurrentIndex(index)
        self.nav_session.setChecked(index == 0)
        self.nav_restore.setChecked(index == 1)

    def update_actions(self):
        enabled = self.project is not None
        self.finish_button.setEnabled(enabled and not self.finishing)
        self.nav_session.setEnabled(enabled)
        self.nav_restore.setEnabled(enabled)
        self.refresh_button.setEnabled(enabled and not self.refreshing and not self.finishing)
        self.project_list.setEnabled(not self.finishing)

    def notes(self):
        return {key: field.text().strip() for key, field in self.note_fields.items()}

    def persist_notes(self):
        self.note_timer.stop()
        if self.project:
            notes = self.notes()
            encoded = json.dumps(notes)
            if self.project["notes"] != encoded:
                try:
                    self.store.set_notes(self.project["id"], notes)
                except sqlite3.Error as exc:
                    self.feedback.setText(f"Не удалось сохранить заметку. {exc}")
                    return
                self.project["notes"] = encoded
                for index in range(self.project_list.count()):
                    item = self.project_list.item(index)
                    if item.data(Qt.ItemDataRole.UserRole)["id"] == self.project["id"]:
                        item.setData(Qt.ItemDataRole.UserRole, self.project)
                        break

    def start_watcher(self):
        observer = Observer()
        root = str(Path(self.project["root"]).resolve())
        try:
            observer.schedule(RepoEvents(root, self.fs_changed.emit), root, recursive=True)
            observer.start()
        except (OSError, RuntimeError):
            return
        self.observer = observer

    def stop_watcher(self):
        if self.observer:
            self.observer.stop()
            self.observer.join(timeout=1)
            self.observer = None

    def schedule_refresh(self):
        if self.project and not self.timer.isActive():
            self.timer.start()

    def submit(self, work, finished):
        task = Task(work)
        self.tasks.add(task)

        def complete(result, error):
            self.tasks.discard(task)
            finished(result, error)

        task.signals.done.connect(complete, Qt.ConnectionType.QueuedConnection)
        self.pool.start(task)

    def refresh(self):
        if not self.project:
            return
        if self.refreshing or self.finishing:
            self.pending_refresh = True
            return
        self.refreshing = True
        self.update_actions()
        project, latest = self.project, self.latest
        self.feedback.setText("Читаем Git-контекст…")

        def finished(result, error):
            self.refreshing = False
            if self.project is project and self.latest is latest:
                self.context = result
                self.render_context()
                self.feedback.setText(str(error) if error else "")
            self.update_actions()
            if self.pending_refresh:
                self.pending_refresh = False
                self.schedule_refresh()

        self.submit(lambda: snapshot(project["root"], latest["baseline"] if latest else None), finished)

    def render_context(self):
        context = self.context
        self.file_list.clear()
        if not context:
            self.summary.setText("Git-контекст ещё не загружен.")
            self.branch.hide()
            for edit in self.git_text.values():
                edit.clear()
            return
        self.branch.setText("⑂  " + context["branch"])
        self.branch.show()
        self.summary.setText(f"Файлы в Git status  ·  {len(context['files'])}     "
                             f"Изменения сессии  ·  {len(context['changed'])}")
        for path in dict.fromkeys([*context["files"], *context["changed"]]):
            state = context["files"].get(path, "—").replace(".", "·")
            item = QListWidgetItem(f"{state}    {path}")
            item.setData(Qt.ItemDataRole.UserRole, path)
            item.setToolTip(path)
            self.file_list.addItem(item)
        self.git_text["diff"].setPlainText(context["diff"] or "Git diff пуст. Новые файлы видны в списке.")
        self.git_text["commits"].setPlainText("\n".join(context["commits"]) or "Новых коммитов нет.")
        self.git_text["docs"].setPlainText("\n\n".join(
            name + "\n\n" + text for name, text in context["docs"].items()
        ) or "В корне проекта нет README или TODO.")

    def add_project(self):
        if self.finishing:
            return
        if len(self.store.projects()) >= 3:
            QMessageBox.information(self, "Проекты", "В пилотной версии доступно три проекта.")
            return
        folder = QFileDialog.getExistingDirectory(self, "Выберите корневую папку Git-репозитория",
                                                  str(Path.home()))
        if not folder:
            return

        def validated(root, error):
            if error:
                QMessageBox.warning(self, "Подключение проекта", str(error))
                return
            dialog = QDialog(self)
            dialog.setWindowTitle("Подключить проект")
            dialog.setMinimumWidth(490)
            box = QVBoxLayout(dialog)
            box.addWidget(label(root, "muted", True))
            form = QFormLayout()
            name = QLineEdit(Path(root).name)
            goal = QLineEdit(placeholderText="Необязательно")
            name.setMaxLength(80)
            goal.setMaxLength(500)
            form.addRow("Название", name)
            form.addRow("Цель проекта", goal)
            box.addLayout(form)
            box.addWidget(button("Подключить", dialog.accept, "accent"))
            if dialog.exec() == QDialog.DialogCode.Accepted:
                try:
                    project_id = self.store.add(root, name.text().strip() or Path(root).name,
                                                goal.text().strip())
                except (ProjectError, sqlite3.Error) as exc:
                    QMessageBox.warning(self, "Подключение проекта", str(exc))
                else:
                    self.reload_projects(project_id)

        self.submit(lambda: validate_root(folder), validated)

    def open_item(self, item):
        self.open_path(item.data(Qt.ItemDataRole.UserRole))

    def open_path(self, relative):
        target = safe_file(self.project["root"], relative) if self.project else None
        if not target:
            QMessageBox.information(self, "Файл недоступен", "Файл отсутствует или находится вне проекта.")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(target))):
            QMessageBox.warning(self, "Файл недоступен", "Система не смогла открыть файл.")

    def finish_session(self):
        if not self.project or self.finishing:
            return
        self.persist_notes()
        notes, project, latest = self.notes(), self.project, self.latest
        self.finishing = True
        self.update_actions()
        self.feedback.setText("Собираем черновик…")

        def finished(context, error):
            if error:
                self.end_finish(str(error))
                return
            self.context = context
            self.render_context()
            draft = template(context, notes)

            def open_draft(value, source):
                self.edit_draft(context, notes, value, source)

            settings = self.store.settings()
            if not settings.get("endpoint") or not settings.get("model"):
                open_draft(draft, "Локальный черновик")
                return
            payload = ai_payload(context, notes, project["goal"])
            if not self.confirm_payload(settings, payload):
                open_draft(draft, "Локальный черновик")
                return
            self.feedback.setText("Ожидаем ответ AI…")

            def completed(value, failure):
                open_draft(draft if failure else value,
                           f"Локальный черновик. {failure}" if failure else "AI-черновик")

            key = self.key
            self.submit(lambda: ai_checkpoint(settings["endpoint"], settings["model"],
                                               key, payload, draft), completed)

        self.submit(lambda: snapshot(project["root"], latest["baseline"] if latest else None), finished)

    def end_finish(self, message=""):
        self.finishing = False
        self.update_actions()
        self.feedback.setText(message)
        if self.pending_refresh:
            self.pending_refresh = False
            self.schedule_refresh()

    def edit_draft(self, context, notes, draft, source):
        dialog = QDialog(self)
        dialog.setWindowTitle("Проверить checkpoint")
        dialog.resize(625, 655)
        dialog_layout = QVBoxLayout(dialog)
        dialog_layout.addWidget(label("Проверить checkpoint", "section"))
        dialog_layout.addWidget(label(source, "muted", True))
        panel = QWidget(objectName="page")
        fields_layout = QVBoxLayout(panel)
        fields_layout.setContentsMargins(0, 2, 6, 2)
        editors = {}
        for field, title in FIELDS.items():
            fields_layout.addWidget(label(title))
            editors[field] = multiline(draft[field], 83 if field in ("changes", "files") else 59)
            fields_layout.addWidget(editors[field])
        fields_layout.addWidget(label("Укажите по одному относительному пути в строке.", "muted"))
        dialog_layout.addWidget(self.scroll(panel), 1)
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(button("Продолжить сессию", dialog.reject))

        def save():
            values = {key: edit.toPlainText().strip() for key, edit in editors.items()}
            paths = [line.strip() for line in values["files"].splitlines() if line.strip()]
            for path in paths:
                parts = Path(path).parts
                if Path(path).is_absolute() or ".." in parts or any(part.lower() == ".git" for part in parts):
                    QMessageBox.warning(dialog, "Важные файлы", "Укажите пути внутри проекта.")
                    return
            values["files"] = "\n".join(dict.fromkeys(paths))
            try:
                self.store.save(self.project["id"], context["branch"], values, context["baseline"], notes)
            except sqlite3.Error as exc:
                QMessageBox.warning(dialog, "Сохранение checkpoint", str(exc))
                return
            dialog.accept()

        actions.addWidget(button("Подтвердить и сохранить", save, "accent"))
        dialog_layout.addLayout(actions)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.latest = self.store.latest(self.project["id"])
            for edit in self.note_fields.values():
                edit.clear()
            self.persist_notes()
            self.render_restore()
            self.show_view(1)
            self.end_finish("Checkpoint сохранён.")
            self.schedule_refresh()
        else:
            self.end_finish("Черновик закрыт. Заметка сохранена.")

    def settings(self):
        if self.finishing:
            return
        current = self.store.settings()
        dialog = QDialog(self)
        dialog.setWindowTitle("Настройки AI")
        dialog.setMinimumWidth(530)
        box = QVBoxLayout(dialog)
        box.addWidget(label("Настройки AI", "section"))
        box.addWidget(label(
            "Полностью пустые URL и модель включают локальный режим. Ключ хранится только до закрытия приложения.",
            "muted", True))
        form = QFormLayout()
        endpoint = QLineEdit(current.get("endpoint", ""))
        endpoint.setPlaceholderText("https://…/v1")
        model = QLineEdit(current.get("model", ""))
        key = QLineEdit(self.key)
        key.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("URL OpenAI-compatible API", endpoint)
        form.addRow("Модель", model)
        form.addRow("API-ключ", key)
        box.addLayout(form)

        def save():
            address, model_name = endpoint.text().strip(), model.text().strip()
            try:
                if address or model_name:
                    if not address or not model_name:
                        raise ProjectError("Заполните URL и модель или оставьте оба поля пустыми.")
                    api_url(address)
                self.store.set_settings({"endpoint": address, "model": model_name})
            except (ProjectError, sqlite3.Error) as exc:
                QMessageBox.warning(dialog, "Настройки AI", str(exc))
                return
            self.key = key.text().strip()
            dialog.accept()

        box.addWidget(button("Сохранить настройки", save, "accent"))
        dialog.exec()

    def confirm_payload(self, settings, payload):
        dialog = QDialog(self)
        dialog.setWindowTitle("Данные для AI")
        dialog.resize(640, 480)
        box = QVBoxLayout(dialog)
        box.addWidget(label("Проверить данные перед отправкой", "section"))
        box.addWidget(label(f"{api_url(settings['endpoint'])}  ·  {settings['model']}", "muted", True))
        preview = QPlainTextEdit(json.dumps(payload, ensure_ascii=False, indent=2), readOnly=True)
        preview.setWordWrapMode(QTextOption.WrapMode.WrapAnywhere)
        box.addWidget(preview, 1)
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(button("Собрать локально", dialog.reject))
        actions.addWidget(button("Отправить в AI", dialog.accept, "accent"))
        box.addLayout(actions)
        return dialog.exec() == QDialog.DialogCode.Accepted

    def closeEvent(self, event):
        if self.finishing:
            event.ignore()
            return
        self.persist_notes()
        if self.project and any(self.notes().values()):
            answer = QMessageBox.question(
                self, "Незавершённая сессия",
                "Заметка сохранена. Закрыть приложение без нового checkpoint?",
                QMessageBox.StandardButton.Close | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Close:
                event.ignore()
                return
        self.stop_watcher()
        super().closeEvent(event)


def main():
    app = QApplication([])
    app.setApplicationName("ContextRestore")
    app.setOrganizationName("ContextRestore")
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    data = os.environ.get("CONTEXTRESTORE_DATA_DIR") or QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.AppLocalDataLocation)
    try:
        window = Window(Path(data) / "contextrestore.sqlite3")
    except (OSError, sqlite3.Error) as exc:
        QMessageBox.critical(None, "ContextRestore", f"Не удалось открыть хранилище. {exc}")
        return 1
    window.show()
    return app.exec()
