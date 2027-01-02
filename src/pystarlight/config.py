"""User configuration: a private TOML file created from the packaged template.

    pystarlight-config init      # write ~/.config/pystarlight/config.toml (mode 600)
    pystarlight-config path      # show which file is in use
    pystarlight-config show      # print the settings, secrets masked

    from pystarlight.config import load
    cfg = load()
    cfg['astrometry']['api_key']
"""

from __future__ import annotations

import copy
import os
import stat
import sys
from pathlib import Path
from typing import Optional

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

TEMPLATE = Path(__file__).with_name('config_template.toml')
SECRET_KEYS = {'api_key', 'password', 'token'}


def user_config_path() -> Path:
    """The user config file: <APPDATA | ~/Library/Application Support | $XDG_CONFIG_HOME>/pystarlight.

    Returns:
        pathlib.Path: .../pystarlight/config.toml (may not exist).
    """
    if sys.platform == 'win32':
        base = Path(os.environ.get('APPDATA', Path.home() / 'AppData' / 'Roaming'))
    elif sys.platform == 'darwin':
        base = Path.home() / 'Library' / 'Application Support'
    else:
        base = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config'))
    return base / 'pystarlight' / 'config.toml'


def project_root() -> Optional[Path]:
    """The source checkout this package runs from (editable install), if any.

    Returns:
        pathlib.Path | None: the folder with pyproject.toml; None for an installed package.
    """
    root = Path(__file__).resolve().parents[2]
    return root if (root / 'pyproject.toml').is_file() else None


def find_config() -> Optional[Path]:
    """The active config file.

    $PYSTARLIGHT_CONFIG, ./pystarlight.toml, <project root>/pystarlight.toml, then the user config
    file. The project-root file is git-ignored, so it can hold the private settings.
    PYSTARLIGHT_CONFIG=none ignores all files (template defaults only).

    Returns:
        pathlib.Path | None: the file; None when there is none.
    """
    env = os.environ.get('PYSTARLIGHT_CONFIG')
    if env == 'none':                      # no config file at all (tests, clean runs)
        return None
    root = project_root()
    for p in (Path(env) if env else None, Path.cwd() / 'pystarlight.toml',
              root / 'pystarlight.toml' if root else None, user_config_path()):
        if p is not None and p.is_file():
            return p
    return None


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def defaults() -> dict:
    """The template's values (config_template.toml).

    Returns:
        dict: the default configuration.
    """
    with open(TEMPLATE, 'rb') as f:
        return tomllib.load(f)


def load(path: Optional[str] = None) -> dict:
    """Template defaults overlaid with the active config file (if any).

    Args:
        path (str | None): the config file; None: find_config().

    Returns:
        dict: the configuration; '_path' names the file read.
    """
    cfg = defaults()
    p = Path(path) if path else find_config()
    if p is not None:
        with open(p, 'rb') as f:
            cfg = _merge(cfg, tomllib.load(f))
        cfg['_path'] = str(p)
    return cfg


def resolve_path(cfg: dict, value: str) -> Optional[Path]:
    """A path from the config: '~' expanded, relative paths taken relative to the config file's folder.

    So they work wherever PyStarLight is started.

    Args:
        cfg (dict): the configuration ('_path').
        value (str): the configured path.

    Returns:
        pathlib.Path | None: the path; None for ''.
    """
    if not value:
        return None
    p = Path(value).expanduser()
    if not p.is_absolute():
        base = Path(cfg['_path']).parent if cfg.get('_path') else Path.cwd()
        p = base / p
    return p


SITE_KEYS = ('name', 'lat', 'lon', 'ele', 'aperture_cm', 'focal_mm', 'sensor_mm', 'mpc_code')


def read_pysyzygos_sites(path: str) -> tuple[dict, Optional[str]]:
    """`sites` and `default_site` from a PySyzygos (formerly PyOccult) sites.py, read as data.

    The file is parsed, never executed.

    Args:
        path (str): the sites.py.

    Returns:
        tuple[dict, str | None]: (sites, default site id).
    """
    import ast
    tree = ast.parse(Path(path).read_text(), filename=str(path))
    found = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id in ('sites', 'default_site'):
                found[node.targets[0].id] = ast.literal_eval(node.value)
    return found.get('sites', {}), found.get('default_site')


def sites(cfg: dict) -> tuple[dict, Optional[str]]:
    """The sites of PySyzygos' sites.py (pysyzygos_sites), read as data.

    Keys as PySyzygos: lat, lon, ele (m), name, aperture_cm, focal_mm. Used only for the station
    dialog's first-time defaults: recordings carry their own station data ([observer]), videos
    without optics use [fallback_equipment].

    Args:
        cfg (dict): the configuration.

    Returns:
        tuple[dict, str | None]: (sites, default site id; default_site in the config wins).
    """
    out, default = {}, None
    # pyoccult_sites: the key's name before PyOccult became PySyzygos (older config files)
    py = resolve_path(cfg, cfg.get('pysyzygos_sites') or cfg.get('pyoccult_sites') or '')
    if py is not None and py.is_file():
        out, default = read_pysyzygos_sites(str(py))
        out = {k: dict(v) for k, v in out.items()}
    default = cfg.get('default_site') or default
    return out, default


def site(cfg: dict, name: Optional[str] = None) -> Optional[dict]:
    """The named site, else $PYSYZYGOS_SITE (or the older $PYOCCULT_SITE), else the default.

    Args:
        cfg (dict): the configuration.
        name (str | None): site id.

    Returns:
        dict | None: {'id', lat, lon, ele, ...}; None if there is none.
    """
    all_sites, default = sites(cfg)
    key = name or os.environ.get('PYSYZYGOS_SITE') or os.environ.get('PYOCCULT_SITE') or default
    if key is None or key not in all_sites:
        return None
    return {'id': key, **all_sites[key]}


def init(path: Optional[str] = None, overwrite: bool = False) -> Path:
    """Copy the template to a config file, readable by the owner only.

    Args:
        path (str | None): where; None: user_config_path().
        overwrite (bool): replace an existing file.

    Returns:
        pathlib.Path: the file written.

    Raises:
        FileExistsError: the file exists and overwrite is False.
    """
    p = Path(path) if path else user_config_path()
    if p.exists() and not overwrite:
        raise FileExistsError(f'{p} exists (use --force to replace it)')
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(TEMPLATE.read_text(encoding='utf-8'), encoding='utf-8')
    p.chmod(stat.S_IRUSR | stat.S_IWUSR)
    return p


def masked(cfg: dict) -> dict:
    """Copy with secrets replaced by '***' (for printing / logs).

    Args:
        cfg (dict): the configuration (nested tables too).

    Returns:
        dict: the masked copy.
    """
    out = {}
    for k, v in cfg.items():
        if isinstance(v, dict):
            out[k] = masked(v)
        else:
            out[k] = '***' if (k in SECRET_KEYS and v) else v
    return out


def main(argv=None):
    """Command line `pystarlight config` (pystarlight-config): init, path, show, sites.

    Args:
        argv (list[str] | None): arguments; None: sys.argv.
    """
    import argparse
    import pprint
    ap = argparse.ArgumentParser(prog='pystarlight-config', description='Manage the PyStarLight config file.')
    sub = ap.add_subparsers(dest='cmd', required=True)
    i = sub.add_parser('init', help='create the private config from the template')
    i.add_argument('--path', help='where to write it (default: user config dir)')
    i.add_argument('--here', action='store_true',
                   help='write pystarlight.toml in the project root (git-ignored) instead')
    i.add_argument('--force', action='store_true', help='replace an existing file')
    sub.add_parser('path', help='show which config file is in use')
    sub.add_parser('show', help='print settings (secrets masked)')
    sub.add_parser('sites', help="list PySyzygos' observing sites (sites.py)")
    a = ap.parse_args(argv)
    if a.cmd == 'init':
        path = a.path
        if a.here:
            root = project_root() or Path.cwd()
            path = str(root / 'pystarlight.toml')
        print(f'wrote {init(path, a.force)}  (edit it; it is private to you)')
    elif a.cmd == 'path':
        print(find_config() or f'no config file; defaults only. Create one: pystarlight-config init '
                                f'(-> {user_config_path()})')
    elif a.cmd == 'sites':
        all_sites, default = sites(load())
        for k, v in all_sites.items():
            mark = '*' if k == default else ' '
            print(f"{mark} {k:30s} lat {v.get('lat', 0):9.5f} lon {v.get('lon', 0):10.5f} "
                  f"{v.get('name', '')}")
    else:
        pprint.pprint(masked(load()), sort_dicts=False)


if __name__ == '__main__':
    sys.exit(main())
