"""Qt binding for the capture GUI: PySide6 (the repo venv: `uv run pystarlight-camera`; PyQt5 has
no aarch64 wheels) or PyQt5 (the Pi's system Python, apt python3-pyqt5).

$PYSTARLIGHT_QT = pyside6 / pyqt5 picks one; default: PySide6 if installed, else PyQt5.
"""
import os

# Qt's Wayland text input logs "Trying to disable ... but 0x0 is focused" on focus changes (a Qt
# bug, harmless). Rules are read when Qt starts; anything the user set in QT_LOGGING_RULES stays.
QUIET_QT_RULE = "qt.qpa.wayland.textinput=false"
os.environ["QT_LOGGING_RULES"] = ";".join(
    r for r in (os.environ.get("QT_LOGGING_RULES"), QUIET_QT_RULE) if r)

_want = os.environ.get("PYSTARLIGHT_QT", "").lower()

if _want != "pyqt5":
    try:
        from PySide6 import QtCore, QtGui, QtWidgets
        Signal, Slot = QtCore.Signal, QtCore.Slot
        QShortcut = QtGui.QShortcut
        API = "PySide6"
    except ImportError:
        if _want == "pyside6":
            raise
        API = None
QT_HINT = """\
The player and the camera need Qt for Python (PySide6 or PyQt5), and this Python has neither.
Install one, then start again:
  in the PyStarLight folder (uv):     uv sync --extra all --extra camera      (PySide6)
  pip, in the virtual environment:    pip install PySide6-Essentials          (or: pip install PyQt5)
  the system Python (Debian / Ubuntu / Raspberry Pi OS):  sudo apt install python3-pyqt5"""

if _want == "pyqt5" or API is None:
    try:
        from PyQt5 import QtCore, QtGui, QtWidgets
    except ImportError as e:
        raise ImportError(f"{e}\n\n{QT_HINT}") from e
    Signal, Slot = QtCore.pyqtSignal, QtCore.pyqtSlot
    QShortcut = QtWidgets.QShortcut
    API = "PyQt5"

__all__ = ["API", "QShortcut", "QtCore", "QtGui", "QtWidgets", "Signal", "Slot",
           "event_pos", "exec_app", "fix_cv2_qt_env"]


def event_pos(e):
    """Mouse / wheel event position in the widget (QPointF) - Qt6: position(); Qt5 mouse
    events: localPos() (QWheelEvent has position() in Qt 5.14+).

    Args:
        e (QMouseEvent | QWheelEvent): the event.

    Returns:
        QPointF: position in widget pixels.
    """
    return e.position() if hasattr(e, "position") else e.localPos()


def exec_app(app):
    """Run the Qt event loop until the application quits (PySide6: exec, PyQt5: exec_).

    Args:
        app (QApplication): the application.

    Returns:
        int: its exit code.
    """
    return app.exec() if hasattr(app, "exec") else app.exec_()


def fix_cv2_qt_env():
    """opencv-python (pulled in by the ravf package) points Qt at its own bundled Qt5 plugins
    on import; Qt (PySide6 above all) then loads the wrong platform plugin. Call before the
    QApplication is made."""
    for key in ("QT_QPA_PLATFORM_PLUGIN_PATH", "QT_QPA_FONTDIR"):
        if f"{os.sep}cv2{os.sep}" in os.environ.get(key, ""):
            del os.environ[key]
