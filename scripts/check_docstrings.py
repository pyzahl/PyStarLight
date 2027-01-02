"""List public functions and methods without a complete Google-style docstring.

    python scripts/check_docstrings.py [PATH ...] [-v]

Public: the name and every enclosing class name without a leading '_' (__init__ counts). Complete:
a docstring, 'Args:' when there are parameters (besides self / cls), 'Returns:' or 'Yields:' when
the function returns a value; a property needs only its summary. Files kept close to PyMovie's
(ocr.py, wcs/manual.py, wcs/astrometry_client.py) are skipped. Without -v: counts per file.
"""

from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / 'src' / 'pystarlight'
VERBATIM = {'ocr.py', 'manual.py', 'astrometry_client.py'}
PROPERTY = {'property', 'cached_property', 'setter'}


def _own_nodes(fn):
    """The nodes of a function body without nested functions, classes and lambdas."""
    stack = list(fn.body)
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            stack.extend(ast.iter_child_nodes(node))


def _returns_value(fn) -> bool:
    for node in _own_nodes(fn):
        if isinstance(node, (ast.Yield, ast.YieldFrom)):
            return True
        if isinstance(node, ast.Return) and node.value is not None and not (
                isinstance(node.value, ast.Constant) and node.value.value is None):
            return True
    return False


def gaps(path: Path) -> list[tuple[int, str]]:
    """(line, qualified name) of the public functions in a file whose docstring is incomplete."""
    out = []

    def visit(body, prefix, public):
        for node in body:
            if isinstance(node, ast.ClassDef):
                visit(node.body, prefix + node.name + '.', public and not node.name.startswith('_'))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if not public or (node.name.startswith('_') and node.name != '__init__'):
                    continue
                a = node.args
                params = [x.arg for x in a.posonlyargs + a.args + a.kwonlyargs
                          if x.arg not in ('self', 'cls')]
                params += [x for x in (a.vararg, a.kwarg) if x]
                doc = ast.get_docstring(node) or ''
                prop = any(getattr(d, 'id', getattr(d, 'attr', '')) in PROPERTY for d in node.decorator_list)
                ok = bool(doc) and (prop or (('Args:' in doc or not params)
                                             and ('Returns:' in doc or 'Yields:' in doc
                                                  or not _returns_value(node))))
                if not ok:
                    out.append((node.lineno, prefix + node.name))
    visit(ast.parse(path.read_text(encoding='utf-8')).body, '', True)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('paths', nargs='*', help='files or folders (default: the package)')
    ap.add_argument('-v', '--verbose', action='store_true', help='one line per function')
    a = ap.parse_args(argv)
    files = []
    for p in (Path(x) for x in a.paths) if a.paths else [PACKAGE]:
        files += sorted(p.rglob('*.py')) if p.is_dir() else [p]
    total = 0
    for f in files:
        if f.name in VERBATIM:
            continue
        found = gaps(f)
        total += len(found)
        if a.verbose:
            print('\n'.join(f'{f}:{line} {name}' for line, name in found))
        elif found:
            print(f'{len(found):4d} {f}')
    print(f'{total} incomplete', file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
