"""python -m pystarlight.confedit FILE [--template DEFAULTS] [--hints HINTS.toml]

Any TOML file, or a Python settings module (literal assignments editable; never run). With a
template, keys the file leaves out show the template's value. PySyzygos, for example:

    python -m pystarlight.confedit ~/PySyzygos/pysyzygos_config.py \\
        --template <PySyzygos>/src/pysyzygos/templates/pysyzygos_config.py
"""

import argparse
import sys


def main(argv=None) -> int:
    """Command line of the editor (module doc): open one settings file.

    Args:
        argv (list[str] | None): arguments without the program name (None: sys.argv).

    Returns:
        int: exit code, 1 when the file cannot be read.

    Raises:
        SystemExit: wrong arguments, or --help.
    """
    ap = argparse.ArgumentParser(prog='python -m pystarlight.confedit',
                                 description='Form editor for TOML and Python settings files.')
    ap.add_argument('file')
    ap.add_argument('--template', help='the defaults (same format): keys left out of FILE show these')
    ap.add_argument('--hints',
                    help='TOML file of hints: choices, paths, secret, raw, readonly, hidden, labels')
    ap.add_argument('--format', choices=('toml', 'py'), help='file format (default: from the suffix)')
    ap.add_argument('--name', default='', help="the program's name for the window title")
    a = ap.parse_args(argv)
    from .model import Hints
    from .qtgui import run
    hints = Hints.from_file(a.hints) if a.hints else None
    return run(a.file, template=a.template, hints=hints, app_name=a.name, fmt=a.format, argv=sys.argv[:1])


if __name__ == '__main__':
    sys.exit(main())
