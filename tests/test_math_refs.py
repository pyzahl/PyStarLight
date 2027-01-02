"""The method slides and the code point at each other.

docs/math/math_slides.tex ends a frame with ``\\coderef{key}{module.function, ...}``; each function
named there says ``Math slides: key.`` in its docstring, and no other docstring claims a slide.
"""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SLIDES = ROOT / 'docs' / 'math' / 'math_slides.tex'
PACKAGE = ROOT / 'src' / 'pystarlight'
CLAIM = re.compile(r'Math slides: (\w+)')


def slide_refs():
    """Return {(module, qualname): key} from the \\coderef lines of the slides."""
    text = SLIDES.read_text(encoding='utf-8')
    refs, keys = {}, []
    for key, funcs in re.findall(r'^\s*\\coderef\{(\w+)\}\{([^}]*)\}', text, flags=re.M):
        keys.append(key)
        for name in funcs.split(','):
            parts = name.strip().split('.')
            for i in range(len(parts) - 1, 0, -1):     # module path = longest existing file
                path = PACKAGE.joinpath(*parts[:i]).with_suffix('.py')
                if path.exists():
                    refs[('.'.join(parts[:i]), '.'.join(parts[i:]))] = key
                    break
            else:
                raise AssertionError(f'{SLIDES.name}: no module for {name.strip()!r} ({key})')
    assert len(keys) == len(set(keys)), f'a \\coderef key used twice: {keys}'
    return refs


def docstring_claims():
    """Return {(module, qualname): key} for every docstring in the package naming a slide."""
    claims = {}
    for path in PACKAGE.rglob('*.py'):
        module = '.'.join(path.relative_to(PACKAGE).with_suffix('').parts)
        tree = ast.parse(path.read_text(encoding='utf-8'))

        def visit(body, prefix, module=module):
            for node in body:
                if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    found = CLAIM.findall(ast.get_docstring(node) or '')
                    if found:
                        claims[(module, prefix + node.name)] = found[0]
                    if isinstance(node, ast.ClassDef):
                        visit(node.body, prefix + node.name + '.', module)
        visit(tree.body, '')
    return claims


def test_every_slide_reference_is_claimed_back():
    claims = docstring_claims()
    for (module, name), key in slide_refs().items():
        where = f'{module}.{name}'
        assert (module, name) in claims, f'{where}: missing or no "Math slides: {key}." in its docstring'
        named = claims[(module, name)]
        assert named == key, f'{where}: docstring names {named}, slides {key}'


def test_no_docstring_claims_a_slide_that_does_not_name_it():
    refs = slide_refs()
    for (module, name), key in docstring_claims().items():
        assert refs.get((module, name)) == key, (
            f'{module}.{name} says "Math slides: {key}" but that frame\'s \\coderef does not list it')
