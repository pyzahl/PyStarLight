"""`pystarlight settings`: the private config in the settings editor (pystarlight.confedit).

    pystarlight settings            the config in use (pystarlight config path), else a new one at
                                    the user config path: it starts empty, every key shows the
                                    template's default, Save writes only what was changed
    pystarlight settings FILE       another file (a .toml with PyStarLight's template and hints;
                                    any other .toml / .py settings file without)

Needs Qt (PySide6 or PyQt5) and tomlkit: extras desktop or camera.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import config

# what the template's comments cannot tell the editor (confedit.model.Hints)
HINTS = {
    'paths': {
        'pysyzygos_sites': 'file',
        'astrometry.astap': 'file',
        'astrometry.astap_db': 'dir',
        'paths.data_root': 'dir',
        'paths.data_dir': 'dir',
        'calibration.dark': 'file',
        'calibration.flat': 'file',
        'calibration.flat_dark': 'file',
        'calibration.file': 'file',
        'catalog.gaia_dir': 'dir',
        'diffraction.qe_table': 'file',
        'prediction.favorites_csv': 'file',
        'dslr.out_dir': 'dir',
        'pysyzygos_observations.inbox': 'dir',
    },
    'choices': {
        'analysis.step_cloud_check': ['auto', 'on', 'off'],
        'observer.telescope_type': ['Refractor', 'Newtonian', 'SCT', 'Dobsonian', 'Binoculars', 'Other',
                                    'None', 'Electronic'],
    },
    'raw': ['display.levels'],          # "auto" or [black, white]
    'secret': ['*.token', '*.api_key'],
}


def gui_available() -> bool:
    """Whether the settings form can run: Qt for Python and tomlkit are installed.

    Returns:
        bool: True when both import.
    """
    try:
        import tomlkit  # noqa: F401

        from .confedit import qtgui  # noqa: F401
    except ImportError:
        return False
    return True


def target(path=None) -> Path:
    """The file to edit: the one given, else the config in use, else a new user config file.

    Args:
        path (str | os.PathLike | None): the file given on the command line.

    Returns:
        pathlib.Path: the file (may not exist yet).
    """
    if path:
        return Path(path).expanduser()
    return config.find_config() or config.user_config_path()


def main(argv=None) -> int:
    """pystarlight settings [FILE] [--no-template]: the config in the form editor.

    With a .toml file and the template, defaults and hints come from config_template.toml and HINTS.

    Args:
        argv (list[str] | None): arguments; None: sys.argv.

    Returns:
        int: exit status (1 without Qt or tomlkit).
    """
    ap = argparse.ArgumentParser(prog='pystarlight settings', description=__doc__.split('\n\n')[0])
    ap.add_argument('file', nargs='?', help='settings file (default: the config in use)')
    ap.add_argument('--no-template', action='store_true',
                    help="the file alone, without PyStarLight's template (defaults) and hints")
    a = ap.parse_args(argv)
    p = target(a.file)
    own = p.suffix.lower() == '.toml' and not a.no_template
    try:
        import tomlkit  # noqa: F401

        from .confedit.qtgui import run
    except ImportError as e:
        print(f'pystarlight settings: {e} (pip install tomlkit PySide6-Essentials)\n\n'
              f'Or edit the file in a text editor: {p}', file=sys.stderr)
        return 1
    return run(p, template=config.TEMPLATE if own else None, hints=HINTS if own else None,
               app_name='PyStarLight', argv=sys.argv[:1])


if __name__ == '__main__':
    sys.exit(main())
