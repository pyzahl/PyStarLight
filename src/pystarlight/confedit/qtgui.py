"""The settings editor window (Qt: PySide6, else PyQt5; $CONFEDIT_QT or $PYSTARLIGHT_QT picks one).

Left: the file's sections. Right, tab Form: one row per key (check box, number, text, drop-down,
file / folder button, or the literal for lists and the like), its help text (the file's comments)
below, a reset button when the file sets it (back to the template's default: the key leaves the
file); tab Text: the whole file. Changes stay in memory until Save (Ctrl+S); the file is checked
to parse, written atomically, and the first save of a session keeps the old file as <file>.bak.

    from pystarlight.confedit.qtgui import run
    run('pystarlight.toml', template='config_template.toml', hints={...}, app_name='PyStarLight')
"""

from __future__ import annotations

import html
import os
import sys
from pathlib import Path

from .model import MISSING, ConflictError, Settings


def _import_qt():
    want = (os.environ.get('CONFEDIT_QT') or os.environ.get('PYSTARLIGHT_QT') or '').lower()
    if want != 'pyqt5':
        try:
            from PySide6 import QtCore, QtGui, QtWidgets
            return QtCore, QtGui, QtWidgets
        except ImportError:
            if want == 'pyside6':
                raise
    try:
        from PyQt5 import QtCore, QtGui, QtWidgets
    except ImportError as e:
        raise ImportError(f'{e}\n\nThe settings editor needs Qt for Python: pip install PySide6-Essentials '
                          '(or PyQt5; Debian / Raspberry Pi OS: sudo apt install python3-pyqt5)') from e
    return QtCore, QtGui, QtWidgets


QtCore, QtGui, QtWidgets = _import_qt()
Qt = QtCore.Qt
QShortcut = getattr(QtGui, 'QShortcut', None) or QtWidgets.QShortcut

PATH_ROLE = Qt.ItemDataRole.UserRole if hasattr(Qt, 'ItemDataRole') else Qt.UserRole
ALL = ('\0all',)
INVALID = 'QLineEdit, QComboBox { border: 1px solid #d33; background: #fff0f0; }'


def _enum(owner, group, name):
    """PySide6 / PyQt6 scoped enums, PyQt5 flat ones."""
    g = getattr(owner, group, None)
    return getattr(g, name) if g is not None and hasattr(g, name) else getattr(owner, name)


def _fixed_font():
    return QtGui.QFontDatabase.systemFont(_enum(QtGui.QFontDatabase, 'SystemFont', 'FixedFont'))


HELP_TEXT_SHARE = 0.72     # help text: this much of the text colour, the rest the background's


def help_color(share: float = HELP_TEXT_SHARE) -> str:
    """A secondary text colour with enough contrast in light and dark themes: the theme's text
    colour mixed with its background (palette(dark) / (mid) are far too faint in some themes).

    Args:
        share (float): share of the text colour, 0-1; the rest is the background's.

    Returns:
        str: the colour as '#rrggbb'.
    """
    pal = QtWidgets.QApplication.palette()
    role = getattr(QtGui.QPalette, 'ColorRole', QtGui.QPalette)
    fg, bg = pal.color(role.WindowText), pal.color(role.Window)
    mix = [round(share * a + (1 - share) * b) for a, b in
           ((fg.red(), bg.red()), (fg.green(), bg.green()), (fg.blue(), bg.blue()))]
    return '#{:02x}{:02x}{:02x}'.format(*mix)


def _short(v, n=60) -> str:
    s = str(v)
    return s if len(s) <= n else s[:n - 1] + '…'


class RowWidget(QtWidgets.QFrame):
    """One setting: name, editor, reset; help and default below."""

    def __init__(self, win: 'SettingsWindow', row):
        """Build the widgets of one setting and show its value.

        Args:
            win (SettingsWindow): the window the row belongs to (its settings take the changes).
            row (Row): the setting.
        """
        super().__init__()
        self.win, self.row = win, row
        self.setObjectName('row')
        g = QtWidgets.QGridLayout(self)
        g.setContentsMargins(6, 5, 6, 5)
        g.setHorizontalSpacing(10)
        g.setVerticalSpacing(2)
        self.name = QtWidgets.QLabel()
        self.name.setTextInteractionFlags(_enum(Qt, 'TextInteractionFlag', 'TextSelectableByMouse'))
        self.name.setMinimumWidth(190)
        self.name.setAlignment(_enum(Qt, 'AlignmentFlag', 'AlignLeft')
                               | _enum(Qt, 'AlignmentFlag', 'AlignVCenter'))
        g.addWidget(self.name, 0, 0)
        self.editor = self._make_editor()
        g.addWidget(self.editor, 0, 1)
        self.reset_btn = QtWidgets.QToolButton()
        self.reset_btn.setText('↺')
        self.reset_btn.setAutoRaise(True)
        self.reset_btn.clicked.connect(self._reset)
        g.addWidget(self.reset_btn, 0, 2)
        self.info = QtWidgets.QLabel()
        self.info.setWordWrap(True)
        self.info.setTextFormat(_enum(Qt, 'TextFormat', 'RichText'))
        self.info.setTextInteractionFlags(_enum(Qt, 'TextInteractionFlag', 'TextSelectableByMouse'))
        g.addWidget(self.info, 1, 0, 1, 3)
        g.setColumnStretch(1, 1)
        self.refresh(row)

    # -- editors
    def _make_editor(self):
        r = self.row
        kind = r.kind
        if kind == 'str' and isinstance(r.value, str) and '\n' in r.value:
            kind = 'raw'
        self.kind = kind
        if not r.editable:
            w = QtWidgets.QLineEdit()
            w.setReadOnly(True)
            w.setStyleSheet(f'color: {help_color()};')
            return w
        if kind == 'bool':
            w = QtWidgets.QCheckBox()
            w.toggled.connect(lambda _=None: self.commit())
            return w
        if kind == 'str' and r.choices:
            w = QtWidgets.QComboBox()
            w.setEditable(True)
            w.addItems([c if c else '' for c in r.choices])
            w.setInsertPolicy(_enum(QtWidgets.QComboBox, 'InsertPolicy', 'NoInsert'))
            w.activated.connect(lambda _=None: self.commit())
            w.lineEdit().editingFinished.connect(self.commit)
            return w
        line = QtWidgets.QLineEdit()
        line.editingFinished.connect(self.commit)
        line.textEdited.connect(lambda _=None: self._check())
        if kind in ('int', 'float', 'raw'):
            line.setFont(_fixed_font())
        if r.secret or kind == 'path':
            box = QtWidgets.QWidget()
            h = QtWidgets.QHBoxLayout(box)
            h.setContentsMargins(0, 0, 0, 0)
            h.addWidget(line, 1)
            btn = QtWidgets.QToolButton()
            if r.secret:
                line.setEchoMode(_enum(QtWidgets.QLineEdit, 'EchoMode', 'Password'))
                btn.setText('Show')
                btn.setCheckable(True)
                btn.toggled.connect(lambda on: line.setEchoMode(_enum(
                    QtWidgets.QLineEdit, 'EchoMode', 'Normal' if on else 'Password')))
            else:
                btn.setText('…')
                btn.setToolTip('Browse')
                btn.clicked.connect(self._browse)
            h.addWidget(btn)
            self.line = line
            return box
        self.line = line
        return line

    def _text(self) -> str:
        if isinstance(self.editor, QtWidgets.QComboBox):
            return self.editor.currentText()
        return self.line.text()

    def _parse(self):
        k = self.kind
        if k == 'bool':                     # a check box: no text to read
            return self.editor.isChecked()
        t = self._text()
        if k == 'int':
            return int(t.strip().replace('_', ''))
        if k == 'float':
            return float(t.strip().replace('_', ''))
        if k == 'raw':
            return self.win.settings.parse_value(t)
        return t

    def _check(self) -> bool:
        if self.kind in ('bool', 'str', 'path') or not self.row.editable:
            return True
        try:
            self._parse()
            ok = True
        except ValueError:
            ok = False
        self.editor.setStyleSheet('' if ok else INVALID)
        return ok

    def show_value(self, v):
        """Put a value into the editor without triggering a commit.

        Args:
            v (Any): the value.
        """
        w, k = self.editor, self.kind
        blocker = QtCore.QSignalBlocker(w)
        if not self.row.editable:
            w.setText(v if isinstance(v, str) else self.win.settings.format_value(v))
        elif k == 'bool':
            w.setChecked(bool(v))
        elif isinstance(w, QtWidgets.QComboBox):
            w.setEditText(str(v))
            i = w.findText(str(v))
            if i >= 0:
                w.setCurrentIndex(i)
        elif k == 'raw':
            self.line.setText(self.win.settings.format_value(v))
        elif k == 'float':
            self.line.setText(repr(float(v)) if isinstance(v, (int, float)) else str(v))
        else:
            self.line.setText(str(v))
        del blocker
        self.editor.setStyleSheet('')

    # -- actions
    def commit(self):
        """Hand the editor's value to the window if it changed; one that does not parse is marked red and
        named in the status bar.
        """
        r = self.row
        if not r.editable:
            return
        try:
            v = self._parse()
        except ValueError as e:
            self.editor.setStyleSheet(INVALID)
            what = {'int': 'a whole number', 'float': 'a number'}.get(self.kind, 'a value')
            self.win.status(f'{r.dotted}: not {what}' + (f' ({e})' if self.kind == 'raw' else ''))
            return
        same_type = type(v) is type(r.value) or (self.kind == 'float' and isinstance(r.value, (int, float)))
        if r.in_file and same_type and v == r.value:
            return
        if not r.in_file and r.default is not MISSING and v == r.default and same_type:
            return                          # unchanged default: keep the key out of the file
        self.win.apply(self, v)

    def _reset(self):
        self.win.reset(self)

    def _browse(self):
        r = self.row
        start = os.path.expanduser(self.line.text() or '') or str(self.win.settings.path.parent)
        if r.path_mode == 'dir':
            p = QtWidgets.QFileDialog.getExistingDirectory(self, r.dotted, start)
        elif r.path_mode == 'save':
            p, _ = QtWidgets.QFileDialog.getSaveFileName(self, r.dotted, start)
        else:
            p, _ = QtWidgets.QFileDialog.getOpenFileName(self, r.dotted, start)
        if p:
            self.line.setText(p)
            self.commit()

    def refresh(self, row):
        """Show the row as the model has it now.

        Args:
            row (Row): the setting, read from the model again.
        """
        self.row = row
        self.show_value(row.value)
        name = html.escape(row.label or row.key)
        mark = '<span style="color:#2a7">●</span> ' if row.changed else ''
        weight = 'bold' if row.changed else 'normal'
        self.name.setText(f'{mark}<span style="font-family:monospace; font-weight:{weight}">{name}</span>')
        where = 'set in the file' if row.in_file else 'not in the file: the default applies'
        self.name.setToolTip(f'{row.dotted}\n{where}')
        can_reset = row.in_file and row.removable and row.default is not MISSING and row.editable
        self.reset_btn.setVisible(can_reset and row.changed)
        self.reset_btn.setToolTip('back to the default: ' + _short(self._fmt(row.default)) +
                                  '\n(the key is removed from the file)' if can_reset else '')
        parts = []
        if self.win.show_help and row.doc:
            parts.append(html.escape(row.doc).replace('\n', '<br>'))
        if row.changed and row.default is not MISSING:
            parts.append(f'<i>default: {html.escape(_short(self._fmt(row.default), 120))}</i>')
        if row.note:
            parts.append(f'<i style="color:#a60">{html.escape(row.note)}</i>')
        self.info.setText(f'<span style="color:{help_color()}">' + '<br>'.join(parts) + '</span>')
        self.info.setVisible(bool(parts))

    def _fmt(self, v):
        if v is MISSING:
            return '(none)'
        if self.row.secret and v:
            return '***'
        return self.win.settings.format_value(v)


class SettingsWindow(QtWidgets.QMainWindow):
    def __init__(self, settings: Settings, app_name: str = ''):
        """Build the window: toolbar, section tree, Form and Text tabs.

        Args:
            settings (Settings): the settings file to edit.
            app_name (str): the program's name for the window title ('' for none).
        """
        super().__init__()
        self.settings = settings
        self.app_name = app_name
        self.show_help = True
        self.widgets = {}
        self._text_loaded = None
        self.resize(1150, 800)

        tb = self.addToolBar('main')
        tb.setMovable(False)
        self.act_save = tb.addAction('Save', self.save)
        self.act_save.setShortcut(QtGui.QKeySequence('Ctrl+S'))
        tb.addAction('Reload', self.reload).setToolTip('read the file again (changes not saved are lost)')
        tb.addAction('Open…', self.open_other).setToolTip('edit another settings file')
        tb.addSeparator()
        self.search = QtWidgets.QLineEdit()
        self.search.setPlaceholderText('Search names and help (Ctrl+F)')
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(320)
        self.search.textChanged.connect(lambda _=None: self.populate())
        tb.addWidget(self.search)
        self.only_changed = QtWidgets.QCheckBox('Changed only')
        self.only_changed.setToolTip('only the settings that differ from the defaults')
        self.only_changed.toggled.connect(lambda _=None: self.populate())
        tb.addWidget(self.only_changed)
        self.help_box = QtWidgets.QCheckBox('Help text')
        self.help_box.setChecked(True)
        self.help_box.toggled.connect(self._toggle_help)
        tb.addWidget(self.help_box)
        self.computed = QtWidgets.QCheckBox('Computed')
        self.computed.setToolTip('also show settings the file computes (read-only here)')
        self.computed.toggled.connect(lambda _=None: self.populate())
        tb.addWidget(self.computed)
        QShortcut(QtGui.QKeySequence('Ctrl+F'), self, activated=lambda: (self.search.setFocus(),
                                                                          self.search.selectAll()))
        QShortcut(QtGui.QKeySequence('Ctrl+Q'), self, activated=self.close)

        split = QtWidgets.QSplitter()
        self.tree = QtWidgets.QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.currentItemChanged.connect(lambda *_: self.populate())
        split.addWidget(self.tree)
        self.tabs = QtWidgets.QTabWidget()
        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.tabs.addTab(self.scroll, 'Form')
        self.text = QtWidgets.QPlainTextEdit()
        self.text.setFont(_fixed_font())
        self.text.setLineWrapMode(_enum(QtWidgets.QPlainTextEdit, 'LineWrapMode', 'NoWrap'))
        self.text.textChanged.connect(self._update_title)
        self.tabs.addTab(self.text, 'Text')
        self._tab = 0
        self.tabs.currentChanged.connect(self._tab_changed)
        split.addWidget(self.tabs)
        split.setSizes([270, 880])
        self.setCentralWidget(split)
        self.path_label = QtWidgets.QLabel()
        self.statusBar().addPermanentWidget(self.path_label)
        self.rebuild()

    # -- building
    def rebuild(self):
        """Read the rows from the model and fill the section tree, the form and the title, the section
        chosen kept.
        """
        s = self.settings
        self.rows = s.rows()
        self.computed.setVisible(any(not r.editable for r in self.rows))
        keep = self._current_path()
        self.tree.blockSignals(True)
        self.tree.clear()
        top = QtWidgets.QTreeWidgetItem(['All settings'])
        top.setData(0, PATH_ROLE, ALL)
        self.tree.addTopLevelItem(top)
        items = {}
        for sec in s.sections():
            title = sec.title or ('General' if not sec.path else sec.path[-1])
            it = QtWidgets.QTreeWidgetItem([title])
            it.setData(0, PATH_ROLE, sec.path)
            it.setToolTip(0, (sec.doc or title)[:600])
            parent = items.get(sec.path[:-1]) if len(sec.path) > 1 else None
            (parent.addChild(it) if parent is not None else self.tree.addTopLevelItem(it))
            items[sec.path] = it
        self.tree_items = items
        self.tree.expandAll()
        self.tree.blockSignals(False)
        target = items.get(keep) if keep not in (None, ALL) else None
        first = self.tree.topLevelItem(min(1, self.tree.topLevelItemCount() - 1))
        self.tree.setCurrentItem(target or (top if keep == ALL else first))
        self._mark_tree()
        self.populate()
        self.path_label.setText(f'{s.backend.language}: {s.path}' + ('' if s.exists else '  (new file)'))
        self._update_title()

    def _current_path(self):
        it = self.tree.currentItem() if hasattr(self, 'tree') else None
        if it is None:
            return None
        p = it.data(0, PATH_ROLE)
        return tuple(p) if p is not None else None

    def _mark_tree(self):
        changed = {}
        for r in self.rows:
            if r.changed:
                for n in range(min(1, len(r.section)), len(r.section) + 1):   # () only its own
                    changed[r.section[:n]] = changed.get(r.section[:n], 0) + 1
        for path, it in self.tree_items.items():
            f = it.font(0)
            f.setBold(path in changed)
            it.setFont(0, f)
            base = it.text(0).split('  (')[0]
            n = sum(1 for r in self.rows if r.changed and r.section == path)
            it.setText(0, f'{base}  ({n})' if n else base)

    def _visible_rows(self):
        q = self.search.text().strip().lower()
        sel = self._current_path() or ALL
        out = []
        for r in self.rows:
            if not r.editable and not self.computed.isChecked():
                continue
            if self.only_changed.isChecked() and not r.changed:
                continue
            if q:
                hay = f'{r.dotted} {r.label} {r.doc}'.lower()
                if not all(w in hay for w in q.split()):
                    continue
            elif sel != ALL and r.section[:len(sel)] != sel:
                continue
            if sel != ALL and sel == () and r.section != () and not q:
                continue
            out.append(r)
        return out

    def populate(self):
        """Fill the form with the rows of the section chosen (or all matching the search)."""
        if not hasattr(self, 'rows'):
            return
        bar = self.scroll.verticalScrollBar()
        pos = bar.value() if getattr(self, '_keep_scroll', False) else 0
        page = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(page)
        v.setContentsMargins(10, 8, 10, 8)
        v.setSpacing(2)
        self.widgets = {}
        docs = {s.path: s for s in self.settings.sections()}
        shown = None
        rows = self._visible_rows()
        for r in rows:
            if r.section != shown:
                shown = r.section
                sec = docs.get(r.section)
                title = '.'.join(r.section) if r.section else 'General'
                head = QtWidgets.QLabel(f'<h3 style="margin:10px 0 2px 0">{html.escape(title)}</h3>')
                v.addWidget(head)
                if sec is not None and sec.doc and self.show_help:
                    d = QtWidgets.QLabel(html.escape(sec.doc).replace('\n', '<br>'))
                    d.setWordWrap(True)
                    d.setStyleSheet(f'color: {help_color()}; margin-bottom: 4px;')
                    d.setTextInteractionFlags(_enum(Qt, 'TextInteractionFlag', 'TextSelectableByMouse'))
                    v.addWidget(d)
            w = RowWidget(self, r)
            self.widgets[r.path] = w
            v.addWidget(w)
        if not rows:
            filtered = self.search.text() or self.only_changed.isChecked()
            msg = 'Nothing matches.' if filtered else 'No settings here.'
            v.addWidget(QtWidgets.QLabel(f'<i>{msg}</i>'))
        v.addStretch(1)
        self.scroll.setWidget(page)
        if pos:
            QtCore.QTimer.singleShot(0, lambda: bar.setValue(pos))

    def _toggle_help(self, on):
        self.show_help = on
        self.populate()

    # -- editing
    def apply(self, w: RowWidget, value):
        """Set a row's value in the model (not saved yet); if the model refuses it, the old value is shown
        again and the reason in the status bar.

        Args:
            w (RowWidget): the row edited.
            value (Any): its new value.
        """
        try:
            self.settings.set(w.row.path, value)
        except (ValueError, KeyError, TypeError) as e:
            self.status(f'{w.row.dotted}: {e}')
            w.show_value(w.row.value)
            return
        self._after_edit(w)
        shown = '***' if w.row.secret else _short(self.settings.format_value(value), 80)
        self.status(f'{w.row.dotted} = {shown}'
                    '   (not saved yet)')

    def reset(self, w: RowWidget):
        """Take a row's key out of the file, back to the template's default (not saved yet).

        Args:
            w (RowWidget): the row.
        """
        try:
            self.settings.reset(w.row.path)
        except ValueError as e:
            self.status(f'{w.row.dotted}: {e}')
            return
        self._after_edit(w)
        self.status(f'{w.row.dotted}: back to the default   (not saved yet)')

    def _after_edit(self, w: RowWidget):
        self.rows = self.settings.rows()
        new = next((r for r in self.rows if r.path == w.row.path), None)
        if new is None:                             # gone (no template value): redraw the page
            self._keep_scroll = True
            self.populate()
            self._keep_scroll = False
        else:
            w.refresh(new)
        self._mark_tree()
        self._update_title()

    def status(self, msg: str, ms: int = 8000):
        """Show a message in the status bar.

        Args:
            msg (str): the message.
            ms (int): how long it stays, in ms (0: until the next one).
        """
        self.statusBar().showMessage(msg, ms)

    def _update_title(self):
        dirty = self.settings.dirty or (self._text_loaded is not None and
                                        self.text.toPlainText() != self._text_loaded)
        name = self.settings.path.name
        app = f' – {self.app_name} settings' if self.app_name else ' – settings'
        self.setWindowTitle(('* ' if dirty else '') + name + app)
        self.act_save.setEnabled(dirty or not self.settings.exists)

    # -- text tab
    def _tab_changed(self, i):
        if self._tab == 1 and i != 1 and not self._take_text():
            self.tabs.blockSignals(True)
            self.tabs.setCurrentIndex(1)
            self.tabs.blockSignals(False)
            return
        self._tab = i
        if i == 1:
            t = self.settings.text()
            self.text.blockSignals(True)
            self.text.setPlainText(t)
            self.text.blockSignals(False)
            self._text_loaded = t
        else:
            self._text_loaded = None
        self._update_title()

    def _take_text(self) -> bool:
        """The Text tab's edits into the model; False (and a message) if they do not parse."""
        if self._text_loaded is None:
            return True
        t = self.text.toPlainText()
        if t == self._text_loaded:
            return True
        try:
            self.settings.set_text(t)
        except (ValueError, SyntaxError) as e:
            QtWidgets.QMessageBox.warning(self, 'Text not valid',
                                          f'The text is not valid {self.settings.backend.language}:\n\n{e}')
            return False
        self._text_loaded = t
        self.rebuild()
        return True

    # -- file
    def save(self) -> bool:
        """Save the file, the Text tab's edits included; asks when another program changed it, and shows
        errors in a box.

        Returns:
            bool: True when the file was written.
        """
        if self._tab == 1 and not self._take_text():
            return False
        try:
            p = self.settings.save()
        except ConflictError:
            box = QtWidgets.QMessageBox(self)
            box.setWindowTitle('File changed')
            box.setText(f'{self.settings.path.name} was changed by another program since it was opened.')
            box.setInformativeText('Overwrite it with your version, or reload it (your changes are lost)?')
            ow = box.addButton('Overwrite', _enum(QtWidgets.QMessageBox, 'ButtonRole', 'AcceptRole'))
            rl = box.addButton('Reload', _enum(QtWidgets.QMessageBox, 'ButtonRole', 'DestructiveRole'))
            box.addButton(_enum(QtWidgets.QMessageBox, 'StandardButton', 'Cancel'))
            box.exec() if hasattr(box, 'exec') else box.exec_()
            if box.clickedButton() is ow:
                p = self.settings.save(force=True)
            else:
                if box.clickedButton() is rl:
                    self.reload(ask=False)
                return False
        except (ValueError, OSError) as e:
            QtWidgets.QMessageBox.critical(self, 'Not saved', str(e))
            return False
        if self._tab == 1:
            self._text_loaded = self.settings.text()
        self.status(f'saved {p}')
        self.path_label.setText(f'{self.settings.backend.language}: {p}')
        self._update_title()
        return True

    def reload(self, ask: bool = True):
        """Read the file again and show its Form tab.

        Args:
            ask (bool): ask first when there are changes not saved.
        """
        if ask and self.settings.dirty and not self._confirm_discard('Reload'):
            return
        try:
            self.settings.reload()
        except (ValueError, SyntaxError) as e:
            QtWidgets.QMessageBox.critical(self, 'Cannot read', str(e))
            return
        self._text_loaded = None
        self.tabs.setCurrentIndex(0)
        self.rebuild()
        self.status('reloaded')

    def open_other(self):
        """Choose another settings file in a dialog and edit it in this window (no template, no hints)."""
        if self.settings.dirty and not self._confirm_discard('Open'):
            return
        p, _ = QtWidgets.QFileDialog.getOpenFileName(self, 'Settings file', str(self.settings.path.parent),
                                                     'Settings (*.toml *.py);;All files (*)')
        if not p:
            return
        try:
            self.settings = Settings(p)
        except (ValueError, SyntaxError, OSError) as e:
            QtWidgets.QMessageBox.critical(self, 'Cannot read', str(e))
            return
        self.app_name = ''
        self.tabs.setCurrentIndex(0)
        self.rebuild()

    def _confirm_discard(self, what: str) -> bool:
        r = QtWidgets.QMessageBox.question(self, what, 'Discard the changes not saved?')
        return r == _enum(QtWidgets.QMessageBox, 'StandardButton', 'Yes')

    def closeEvent(self, ev):
        """Qt's close event: offers to save changes first, Cancel keeps the window open.

        Args:
            ev (QtGui.QCloseEvent): the event, accepted or ignored here.
        """
        dirty = self.settings.dirty or (self._text_loaded is not None and
                                        self.text.toPlainText() != self._text_loaded)
        if dirty:
            sb = lambda n: _enum(QtWidgets.QMessageBox, 'StandardButton', n)  # noqa: E731
            r = QtWidgets.QMessageBox.question(self, 'Unsaved changes', 'Save the changes before closing?',
                                               sb('Save') | sb('Discard') | sb('Cancel'))
            if r == sb('Cancel') or (r == sb('Save') and not self.save()):
                ev.ignore()
                return
        ev.accept()


def run(path, template=None, hints=None, app_name: str = '', fmt=None, argv=None) -> int:
    """Open the editor window on a settings file and run Qt until it closes.

    Args:
        path (str | Path): the settings file (need not exist yet).
        template (str | Path | None): the defaults in the same format.
        hints (Hints | dict | None): choices, paths, secrets, labels ... by key pattern.
        app_name (str): the program's name for the window title.
        fmt (str | None): 'toml' or 'py'; None: from the suffix.
        argv (list[str] | None): arguments for a new QApplication (default: the program's name).

    Returns:
        int: exit code: Qt's, or 1 when the settings cannot be read (shown in a box).
    """
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(list(argv or sys.argv[:1]))
    if app_name:
        app.setApplicationName(f'{app_name} settings')
    try:
        settings = Settings(path, template=template, hints=hints, fmt=fmt)
    except (ValueError, SyntaxError) as e:
        QtWidgets.QMessageBox.critical(None, 'Cannot read the settings', f'{Path(path)}:\n\n{e}')
        return 1
    win = SettingsWindow(settings, app_name=app_name)
    win.show()
    return app.exec() if hasattr(app, 'exec') else app.exec_()
