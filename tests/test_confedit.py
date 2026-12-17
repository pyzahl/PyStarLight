"""confedit: the settings editor's model (TOML, Python settings) and its Qt window."""

import os
import stat
from pathlib import Path

import pytest

pytest.importorskip('tomlkit')

from pystarlight.confedit.model import MISSING, ConflictError, PyFile, Settings, TomlFile  # noqa: E402

TEMPLATE = '''\
# Program settings
#
# header text, not any key's

top = "x"                  # a root key

[astro]
# The solver table: what it does,
# over several lines,
# so it is the table's help.
solver = "auto"            # "auto", "astap" or "nova"
api_key = ""
timeout_s = 900
scale = 2.0
hint = true
levels = "auto"
data_dir = ""

# the next table
[a.b]
x = [1, 2]                 # a list
'''

USER = '''\
[astro]
solver = "astap"     # mine
timeout_s = 900
'''


@pytest.fixture
def files(tmp_path):
    t = tmp_path / 'template.toml'
    t.write_text(TEMPLATE)
    u = tmp_path / 'user.toml'
    u.write_text(USER)
    os.chmod(u, 0o600)
    return t, u


def rows_by(s):
    return {r.dotted: r for r in s.rows()}


def test_toml_rows_overlay_the_template(files):
    t, u = files
    s = Settings(u, template=t)
    r = rows_by(s)
    assert list(r)[:3] == ['top', 'astro.solver', 'astro.api_key']        # the template's order
    assert r['astro.solver'].value == 'astap' and r['astro.solver'].in_file and r['astro.solver'].changed
    assert r['astro.timeout_s'].in_file and not r['astro.timeout_s'].changed
    assert r['astro.scale'].value == 2.0 and not r['astro.scale'].in_file
    assert r['a.b.x'].kind == 'raw' and r['a.b.x'].value == [1, 2]
    assert r['astro.hint'].kind == 'bool' and r['astro.timeout_s'].kind == 'int'
    assert r['astro.scale'].kind == 'float'
    assert r['astro.api_key'].secret
    assert r['astro.data_dir'].kind == 'path' and r['astro.data_dir'].path_mode == 'dir'
    assert r['astro.solver'].choices == ['auto', 'astap', 'nova']


def test_toml_help_text(files):
    t, u = files
    s = Settings(u, template=t)
    r = rows_by(s)
    assert r['top'].doc == 'a root key'                     # not the file's header comment
    assert r['astro.solver'].doc == '"auto", "astap" or "nova"'
    secs = {x.path: x.doc for x in s.sections()}
    assert secs[('astro',)].startswith('The solver table: what it does, over several lines')
    assert r['a.b.x'].doc == 'a list'


def test_toml_edit_keeps_comments_and_inserts_in_the_table(files):
    t, u = files
    s = Settings(u, template=t)
    s.set(('astro', 'solver'), 'nova')
    s.set(('astro', 'scale'), 3.5)                          # not in the file yet
    s.set(('a', 'b', 'x'), [3])                             # a table the file does not have
    text = s.text()
    assert 'solver = "nova"     # mine' in text
    assert text.index('scale = 3.5') < text.index('[a.b]')
    s.reset(('astro', 'timeout_s'))
    assert 'timeout_s' not in s.text()
    r = rows_by(s)
    assert r['astro.timeout_s'].value == 900 and not r['astro.timeout_s'].in_file
    assert r['a.b.x'].value == [3]


def test_toml_new_key_goes_before_the_next_tables_comment(tmp_path):
    p = tmp_path / 'c.toml'
    p.write_text('[a]\nx = 1\n\n# about b\n[b]\ny = 2\n')
    s = Settings(p)
    s.set(('a', 'z'), 'new')
    assert s.text() == '[a]\nx = 1\nz = "new"\n\n# about b\n[b]\ny = 2\n'


def test_save_checks_backs_up_keeps_mode_and_sees_conflicts(files):
    t, u = files
    s = Settings(u, template=t)
    assert not s.dirty
    s.set(('astro', 'hint'), False)
    assert s.dirty
    s.save()
    assert stat.S_IMODE(os.stat(u).st_mode) == 0o600
    bak = u.with_name('user.toml.bak')
    assert bak.read_text() == USER and stat.S_IMODE(os.stat(bak).st_mode) == 0o600
    assert 'hint = false' in u.read_text() and not s.dirty
    u.write_text(u.read_text() + '\n# edited elsewhere\n')
    os.utime(u, ns=(1, 1))
    s.set(('astro', 'hint'), True)
    with pytest.raises(ConflictError):
        s.save()
    s.save(force=True)
    assert 'hint = true' in u.read_text()


def test_a_new_file_holds_only_the_changes(tmp_path, files):
    t, _ = files
    p = tmp_path / 'sub' / 'new.toml'
    s = Settings(p, template=t)
    assert not s.exists and rows_by(s)['astro.solver'].value == 'auto'
    s.set(('astro', 'solver'), 'nova')
    s.save()
    assert p.read_text().strip() == '[astro]\nsolver = "nova"'
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600


def test_set_text_refuses_broken_toml(files):
    t, u = files
    s = Settings(u, template=t)
    with pytest.raises(ValueError):
        s.set_text('[astro\nsolver = 1')
    s.set_text('[astro]\nsolver = "x"\n')
    assert rows_by(s)['astro.solver'].value == 'x'


def test_toml_values_as_text():
    assert TomlFile.format_value('a"b') == '"a\\"b"'
    assert TomlFile.format_value([1, 'x']) == '[1, "x"]'
    assert TomlFile.parse_value('[0.5, "a"]') == [0.5, 'a']
    with pytest.raises(ValueError):
        TomlFile.parse_value('[1,')


PY_TEMPLATE = '''\
### SETTINGS FOR A PROGRAM ###
import os as _os

### SEARCH

ct, days = "2026-10-01T00:00:00", 20   # start (UTC), days to search
mode = "corridor"   # "corridor" or "windows"
# the reach
reach_km = 20
gaia_dir = "gaia"
gaia_dir = _os.environ.get("CAT", gaia_dir)
try:
    from targets import targets
except ImportError:
    targets = ["1", "2"]

### SITE
LAT = site_lat()          # computed
flag = True; other = 1
'''


def test_python_settings_read_without_running(tmp_path):
    t = tmp_path / 'tmpl.py'
    t.write_text(PY_TEMPLATE)
    u = tmp_path / 'mine.py'
    u.write_text(PY_TEMPLATE.replace('reach_km = 20', 'reach_km = 35'))
    s = Settings(u, template=t)                  # site_lat() would fail if the file were run
    r = rows_by(s)
    assert 'SEARCH.ct' in r and r['SEARCH.ct'].value == '2026-10-01T00:00:00'
    assert r['SEARCH.days'].value == 20 and not r['SEARCH.days'].removable
    assert r['SEARCH.reach_km'].changed and r['SEARCH.reach_km'].doc == 'the reach'
    assert r['SEARCH.mode'].choices == ['corridor', 'windows']
    assert 'assigned again' in r['SEARCH.gaia_dir'].note
    assert not r['SITE.LAT'].editable and r['SITE.LAT'].value == 'site_lat()'
    assert 'targets' not in {x.key for x in s.rows()}           # inside try: not a setting here
    assert not r['SITE.flag'].removable                          # shares its line


def test_python_settings_edit_in_place(tmp_path):
    u = tmp_path / 'mine.py'
    u.write_text(PY_TEMPLATE)
    s = Settings(u, template=u)
    s.set(('SEARCH', 'days'), 30)
    s.set(('SEARCH', 'mode'), 'windows')
    s.set(('SITE', 'flag'), False)
    s.set(('SITE', 'brand_new'), [1, 'a'])
    text = s.text()
    assert 'ct, days = "2026-10-01T00:00:00", 30   # start (UTC), days to search' in text
    assert 'mode = "windows"   # "corridor" or "windows"' in text
    assert 'flag = False; other = 1' in text
    assert text.endswith('brand_new = [1, "a"]\n')
    s.reset(('SEARCH', 'reach_km'))
    assert 'reach_km' not in s.text() and '# the reach' in s.text()
    with pytest.raises(ValueError):
        s.set(('SITE', 'LAT'), 1.0)
    PyFile.check(s.text())


def test_python_values():
    assert PyFile.format_value({'a': (1,), 'b': None}) == '{"a": (1,), "b": None}'
    assert PyFile.parse_value(' [1, "x"] ') == [1, 'x']
    with pytest.raises(ValueError):
        PyFile.parse_value('os.system("x")')


def test_pystarlight_template_reads(tmp_path):
    from pystarlight import config
    from pystarlight.settings import HINTS
    s = Settings(tmp_path / 'none.toml', template=config.TEMPLATE, hints=HINTS)
    r = rows_by(s)
    assert len(r) > 150 and all(not x.in_file for x in r.values())
    assert r['astrometry.api_key'].secret and r['pysyzygos_observations.token'].secret
    assert r['display.levels'].kind == 'raw'
    assert r['calibration.method'].choices == ['mean', 'median']
    assert r['observer.telescope_type'].choices[0] == 'Refractor'
    assert r['astrometry.solver'].default == 'auto' and r['astrometry.solver'].value == 'auto'
    assert r['analysis.target_radii_fwhm'].default is not MISSING
    assert any(sec.path == ('observer',) and 'Station and equipment' in sec.doc for sec in s.sections())


# ------------------------------------------------------------------------------- Qt window
@pytest.fixture
def qapp(monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    qtgui = pytest.importorskip('pystarlight.confedit.qtgui')
    app = qtgui.QtWidgets.QApplication.instance() or qtgui.QtWidgets.QApplication([])
    return qtgui, app


def test_window_edits_and_saves(qapp, files):
    qtgui, app = qapp
    t, u = files
    win = qtgui.SettingsWindow(Settings(u, template=t), app_name='Test')
    assert not win.windowTitle().startswith('*')
    win.search.setText('timeout')
    assert list(win.widgets) == [('astro', 'timeout_s')]
    w = win.widgets[('astro', 'timeout_s')]
    w.line.setText('12x')
    w.commit()
    assert 'timeout_s = 900' in win.settings.text()              # not a number: not taken
    w.line.setText('120')
    w.commit()
    assert 'timeout_s = 120' in win.settings.text() and win.windowTitle().startswith('*')
    assert w.reset_btn.isEnabled()
    win.search.setText('')
    win.only_changed.setChecked(True)
    assert set(win.widgets) == {('astro', 'solver'), ('astro', 'timeout_s')}
    win.widgets[('astro', 'timeout_s')].reset_btn.click()
    assert 'timeout_s' not in win.settings.text()
    assert win.save()
    assert 'timeout_s' not in u.read_text() and not win.windowTitle().startswith('*')
    win.settings._saved = win.settings.text()                    # nothing to ask when closing
    win.close()


def test_window_text_tab_round_trip(qapp, files):
    qtgui, app = qapp
    t, u = files
    win = qtgui.SettingsWindow(Settings(u, template=t))
    win.tabs.setCurrentIndex(1)
    assert win.text.toPlainText() == USER
    win.text.setPlainText(USER.replace('"astap"', '"nova"'))
    win.tabs.setCurrentIndex(0)
    assert win.settings.row(('astro', 'solver')).value == 'nova'
    win.tabs.setCurrentIndex(1)
    win.text.setPlainText('[astro\n')
    box = []
    import pystarlight.confedit.qtgui as g
    orig = g.QtWidgets.QMessageBox.warning
    g.QtWidgets.QMessageBox.warning = staticmethod(lambda *a: box.append(a))
    try:
        win.tabs.setCurrentIndex(0)
    finally:
        g.QtWidgets.QMessageBox.warning = orig
    assert box and win.tabs.currentIndex() == 1                  # stays on the broken text
    win.settings._saved = win.settings.text()
    win._text_loaded = None
    win.close()


def test_every_editor_commits_and_check_boxes_toggle(qapp, tmp_path):
    """Each kind of editor reads its own value (a check box has no text line), on our own template."""
    import pystarlight
    qtgui, app = qapp
    t = Path(pystarlight.__file__).with_name('config_template.toml')
    win = qtgui.SettingsWindow(Settings(tmp_path / 'c.toml', template=t))
    win.search.setText('e')                                      # rows of many sections at once
    kinds = set()
    for w in list(win.widgets.values()):
        if w.row.editable:
            w._parse()
            w.commit()
            kinds.add(w.kind)
    assert {'bool', 'int', 'float', 'str'} <= kinds
    assert not win.settings.text().strip()                       # nothing changed: nothing written
    win.search.setText('step_single_event')
    key = ('analysis', 'step_single_event')
    win.widgets[key].editor.click()
    assert win.settings.row(key).value is True
    assert 'step_single_event = true' in win.settings.text()
    win.widgets[key].editor.click()
    assert win.settings.row(key).value is False
    win.settings._saved = win.settings.text()
    win.close()
