"""confedit: a form editor for settings files (TOML, Python literal settings), kept apart from
the rest of PyStarLight so other programs (PySyzygos) can use it as it is.

    model.py   the settings model, no GUI toolkit (tomlkit for TOML; ast for Python, never run)
    qtgui.py   the Qt window (PySide6 or PyQt5)

    python -m pystarlight.confedit FILE [--template DEFAULTS] [--hints HINTS.toml]
"""
from .model import MISSING, ConflictError, Hints, PyFile, Row, Settings, TomlFile  # noqa: F401
