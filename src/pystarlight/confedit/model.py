"""The settings model of the editor, free of any GUI toolkit (a NiceGUI or Qt front end alike).

A settings file is read by a backend that keeps it as text: every change rewrites only the value
it touches, so comments, order and layout stay as the person wrote them.

    TomlFile   TOML through tomlkit (comments, order and formatting kept)
    PyFile     a Python settings module (e.g. PySyzygos' pysyzygos_config.py): top-level
               assignments of literals are editable (`x = 3`, `a, b = 1, "x"`), anything computed
               is shown read-only. The file is parsed with ast, NEVER executed.

`Settings` lays the person's file over a template (the defaults, as PyStarLight's
config_template.toml or PySyzygos' templates/pysyzygos_config.py): a key left out of the file
shows the template's value, "reset" removes the key from the file again. The comments above and
after a key (the template's first, else the file's) become its help text.

    s = Settings('pystarlight.toml', template='config_template.toml', hints=HINTS)
    for row in s.rows(): ...
    s.set(('astrometry', 'solver'), 'astap'); s.save()
"""

from __future__ import annotations

import ast
import fnmatch
import json
import math
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib


class _Missing:
    def __repr__(self):
        return 'MISSING'

    def __bool__(self):
        return False


MISSING = _Missing()
SECRET_NAMES = ('api_key', 'apikey', 'password', 'passwd', 'token', 'secret')


class ConflictError(RuntimeError):
    """The file was changed on disk since it was read."""


@dataclass
class Item:
    """One key as a backend reads it."""
    section: tuple
    key: str
    value: Any
    doc: str = ''
    editable: bool = True
    note: str = ''              # why it is read-only, or what else to know (re-assigned later, ...)
    removable: bool = True


@dataclass
class SectionInfo:
    path: tuple
    title: str
    doc: str = ''


# ---------------------------------------------------------------------------- comment helpers
def _comment_text(line: str) -> str:
    s = line.strip()
    return s[1:].strip() if s.startswith('#') else ''


def _trailing_comment(line: str) -> str:
    """The '# ...' after the code on a line ('' if none), strings skipped."""
    q = None
    i = 0
    while i < len(line):
        c = line[i]
        if q:
            if c == '\\' and q in ('"', "'") and q != "'''":
                i += 2
                continue
            if c == q:
                q = None
        elif c in ('"', "'"):
            q = c
        elif c == '#':
            return line[i + 1:].strip()
        i += 1
    return ''


def _key_doc(lines: list, first: int, last: int, stop_above: int = -1) -> str:
    """Help text of the statement on lines first..last (0-based): the comment lines right above it
    (no blank line between, not above stop_above), its trailing comment, and the comment-only
    lines right below that continue it (indented, as `key = 1   # text ...\\n    # ... more`)."""
    above = []
    i = first - 1
    indent = len(lines[first]) - len(lines[first].lstrip())
    while (i > stop_above and lines[i].strip().startswith('#') and not _is_header(lines[i])
           and len(lines[i]) - len(lines[i].lstrip()) <= indent):     # deeper: the line above's tail
        above.insert(0, _comment_text(lines[i]))
        i -= 1
    tail = [t for t in (_trailing_comment(lines[k]) for k in range(first, last + 1)) if t]
    if tail:
        j = last + 1
        while j < len(lines) and lines[j].startswith((' ', '\t')) and lines[j].strip().startswith('#'):
            tail.append(_comment_text(lines[j]))
            j += 1
    return _join(above + tail)


def _join(parts: list) -> str:
    """Comment lines to text: wrapped lines joined, blank comment lines kept as paragraph breaks."""
    out, para = [], []
    for p in parts:
        if p:
            para.append(p)
        elif para:
            out.append(' '.join(para))
            para = []
    if para:
        out.append(' '.join(para))
    return '\n'.join(out)


def _own_block(block: list, lines: list, j: int) -> bool:
    """Do the comment lines right after a section header (ending before line j) describe the
    section rather than its first key? Yes when a blank line follows them or they are long."""
    return bool(block) and (j >= len(lines) or not lines[j].strip() or len(block) >= OWN_BLOCK_LINES)


OWN_BLOCK_LINES = 3     # a comment block this long under a header is the section's help


def _is_header(line: str) -> bool:          # a Python file's '### SECTION' line
    return bool(re.match(r'\s*###', line))


# ---------------------------------------------------------------------------------- TOML backend
class TomlFile:
    """A TOML file through tomlkit. Tables are sections (nested by their dotted path); keys are
    values, also inline tables and arrays (edited as TOML text). Arrays of tables: read-only."""
    suffixes = ('.toml',)
    language = 'TOML'
    flat = False

    def __init__(self, text: str = ''):
        """Parse a TOML text.

        Args:
            text (str): the file's content ('' for a new file).

        Raises:
            ValueError: the text is not valid TOML.
        """
        self.load(text)

    def load(self, text: str):
        """Parse a text and put it in place of the one held.

        Args:
            text (str): the file's content.

        Raises:
            ValueError: the text is not valid TOML.
        """
        import tomlkit
        self._tk = tomlkit
        self.doc = tomlkit.parse(text)
        self._text = text
        self._docs = self._scan_docs(text)

    def text(self) -> str:
        """The file's content with the changes made so far.

        Returns:
            str: TOML text, comments and layout kept.
        """
        return self.doc.as_string()

    # -- reading
    def sections(self) -> list:
        """The tables of the file, parents before their children.

        Returns:
            list[SectionInfo]: the root (path ()) first, then each table in the file's order.
        """
        out = [SectionInfo((), '', self._docs.get(((), None), ''))]

        def walk(cont, path):
            for k, it in _children(cont):
                if isinstance(it, self._tk.items.Table):
                    p = path + (k,)
                    out.append(SectionInfo(p, k, self._docs.get((p, None), '')))
                    walk(it, p)
        walk(self.doc, ())
        return out

    def items(self) -> list:
        """The keys of every table.

        Returns:
            list[Item]: one per key, plain Python values; arrays of tables are not editable.
        """
        out = []
        tk = self._tk

        def walk(cont, path):
            for k, it in _children(cont):
                if isinstance(it, tk.items.Table):
                    walk(it, path + (k,))
                elif isinstance(it, tk.items.AoT):
                    out.append(Item(path, k, it.unwrap(), self._docs.get((path, k), ''), editable=False,
                                    note='an array of tables: edit it in the Text tab'))
                else:
                    out.append(Item(path, k, it.unwrap(), self._docs.get((path, k), '')))
        walk(self.doc, ())
        return out

    def _scan_docs(self, text: str) -> dict:
        """{(section, key): help, (section, None): the table's own help}, from the comment lines.
        A table's help: the comments right after its header when a blank line or a further
        comment block follows (else they belong to the first key), or right above the header."""
        lines = text.splitlines()
        docs = {}
        section, header_at = (), -1
        i = 0
        while i < len(lines):
            s = lines[i].strip()
            m = re.match(r'\[\s*([^\[\]]+?)\s*\]\s*(#.*)?$', s)
            if m:
                section = tuple(_split_dotted(m.group(1)))
                above = []
                j = i - 1
                while j >= 0 and lines[j].strip().startswith('#'):
                    above.insert(0, _comment_text(lines[j]))
                    j -= 1
                block, j = [], i + 1
                while j < len(lines) and lines[j].strip().startswith('#'):
                    block.append(_comment_text(lines[j]))
                    j += 1
                own = block if _own_block(block, lines, j) else []
                docs[(section, None)] = _join(own or above)
                header_at = i + len(own)
                i += 1
                continue
            if s.startswith('[['):
                section, header_at = ('[[',), i
                i += 1
                continue
            m = re.match(r'\s*("[^"]*"|\'[^\']*\'|[A-Za-z0-9_-]+(?:\s*\.\s*[A-Za-z0-9_-]+)*)\s*=', lines[i])
            if m:
                last = _value_end(lines, i, lines[i][m.end():])
                key = _split_dotted(m.group(1))
                stop = header_at if header_at >= 0 else -1
                if section == () and not any(re.match(r'\s*[A-Za-z0-9_"\'-]+\s*=', ln) for ln in lines[:i]):
                    stop = max(stop, _first_paragraph_end(lines))   # the file's own header comment
                docs[(section + tuple(key[:-1]), key[-1])] = _key_doc(lines, i, last, stop)
                i = last + 1
                continue
            i += 1
        return docs

    # -- writing
    def _table(self, section: tuple, create: bool):
        cont = self.doc
        for n, part in enumerate(section):
            if part not in cont:
                if not create:
                    return None
                cont[part] = self._tk.table(is_super_table=n < len(section) - 1)
            cont = cont[part]
        return cont

    def set(self, section: tuple, key: str, value: Any):
        """Set a key, in place when the file has it, else after the table's last key (missing tables are
        made).

        Args:
            section (tuple): the table's path, () for the root.
            key (str): the key's name.
            value (Any): the new value.

        Raises:
            TypeError: the value has no TOML form.
        """
        t = self._table(section, create=True)
        if key in t:
            t[key] = value                      # tomlkit keeps the line's trailing comment
            return
        body = t.value.body if hasattr(t, 'value') else t.body
        tk = self._tk
        idx = [n for n, (k, it) in enumerate(body)
               if k is not None and not isinstance(it, (tk.items.Table, tk.items.AoT))]
        try:                                    # after the table's last key: tomlkit's add() puts it
            cont = t.value if hasattr(t, 'value') else t        # after the next table's comments
            if not idx:
                raise AttributeError
            cont._insert_at(idx[-1] + 1, key, value)
        except (AttributeError, TypeError, ValueError):
            t.add(key, value)

    def remove(self, section: tuple, key: str):
        """Take a key out of the file; nothing happens when it is not there.

        Args:
            section (tuple): the table's path, () for the root.
            key (str): the key's name.
        """
        t = self._table(section, create=False)
        if t is not None and key in t:
            del t[key]

    # -- values as text (the editor's raw fields)
    @staticmethod
    def format_value(v: Any) -> str:
        """A value as TOML text, as it would stand after the '='.

        Args:
            v (Any): the value.

        Returns:
            str: the TOML text (strings in double quotes).

        Raises:
            TypeError: the value has no TOML form.
        """
        if isinstance(v, str):
            return json.dumps(v, ensure_ascii=False)
        if isinstance(v, bool):
            return 'true' if v else 'false'
        if isinstance(v, float):
            if math.isnan(v):
                return 'nan'
            if math.isinf(v):
                return 'inf' if v > 0 else '-inf'
        import tomlkit
        return tomlkit.item(v).as_string()

    @staticmethod
    def parse_value(text: str) -> Any:
        """The value of a TOML text (the inverse of `format_value`).

        Args:
            text (str): TOML text of one value.

        Returns:
            Any: the value as a Python object.

        Raises:
            ValueError: the text is not a TOML value.
        """
        try:
            return tomllib.loads(f'v = {text}')['v']
        except tomllib.TOMLDecodeError as e:
            raise ValueError(f'not a TOML value: {e}') from None

    @staticmethod
    def check(text: str):
        """Raise ValueError if the text is not valid TOML.

        Args:
            text (str): the whole file's text.

        Raises:
            ValueError: the text is not valid TOML.
        """
        try:
            tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            raise ValueError(str(e)) from None


def _children(cont):
    """(key, tomlkit item) of a document or table, items not unwrapped (dict.items() would)."""
    import tomlkit
    c = cont.value if isinstance(cont, tomlkit.items.Table) else cont     # a document is a Container
    return [(k, c.item(k)) for k in c.keys()]


def _split_dotted(s: str) -> list:
    out = []
    for m in re.finditer(r'"((?:[^"\\]|\\.)*)"|\'([^\']*)\'|([A-Za-z0-9_-]+)', s):
        out.append(next(g for g in m.groups() if g is not None))
    return out


def _first_paragraph_end(lines: list) -> int:
    """Index of the blank line that ends a file's opening comment block (-1 if none)."""
    for i, ln in enumerate(lines):
        if not ln.strip():
            return i
        if not ln.strip().startswith('#'):
            return -1
    return -1


def _value_end(lines: list, i: int, rest: str) -> int:
    """Last line of a TOML value starting on line i (multi-line arrays, inline tables, strings)."""
    depth, q, j, s = 0, None, i, rest
    while True:
        k = 0
        while k < len(s):
            if q:
                if s.startswith(q, k):
                    k += len(q)
                    q = None
                    continue
                if s[k] == '\\' and q in ('"', '"""'):
                    k += 2
                    continue
            elif s.startswith(('"""', "'''"), k):
                q = s[k:k + 3]
                k += 3
                continue
            elif s[k] in '"\'':
                q = s[k]
            elif s[k] == '#':
                break
            elif s[k] in '[{':
                depth += 1
            elif s[k] in ']}':
                depth -= 1
            k += 1
        if q in ('"', "'"):
            q = None                            # a basic string never spans lines
        if (depth <= 0 and q is None) or j + 1 >= len(lines):
            return j
        j += 1
        s = lines[j]


# -------------------------------------------------------------------------------- Python backend
@dataclass
class _Span:
    start: int          # character offsets into the text
    end: int


class PyFile:
    """A Python settings module, read with ast (never run). Editable: top-level `name = literal`
    and `a, b = literal, literal`; computed values (`site.get(...)`, os.environ, ...) and anything
    inside if / try blocks are read-only. '### TITLE' comment lines start sections. A name assigned
    more than once: the first literal assignment is edited (later ones are noted)."""
    suffixes = ('.py',)
    language = 'Python'
    flat = True         # one namespace: the '### ' sections are headings, a key is its name alone

    def __init__(self, text: str = ''):
        """Parse a Python settings module (never run).

        Args:
            text (str): the file's content ('' for a new file).

        Raises:
            SyntaxError: the text is not valid Python.
        """
        self.load(text)

    def load(self, text: str):
        """Parse a text and put it in place of the one held.

        Args:
            text (str): the file's content.

        Raises:
            SyntaxError: the text is not valid Python.
        """
        self._t = text
        tree = ast.parse(text)                  # SyntaxError for a broken file: the caller shows it
        self._index(tree)

    def text(self) -> str:
        """The file's content with the changes made so far.

        Returns:
            str: Python source text.
        """
        return self._t

    def _offsets(self):
        starts, pos = [], 0
        for ln in self._t.splitlines(keepends=True):
            starts.append(pos)
            pos += len(ln)
        starts.append(pos)
        return starts

    def _char(self, starts, lineno, col_bytes):
        line = self._t.splitlines(keepends=True)[lineno - 1] if lineno - 1 < len(starts) - 1 else ''
        return starts[lineno - 1] + len(line.encode('utf-8')[:col_bytes].decode('utf-8', 'replace'))

    def _index(self, tree):
        lines = self._t.splitlines()
        starts = self._offsets()
        heads = [(n, re.sub(r'^\s*#+\s*|\s*#*\s*$', '', ln)) for n, ln in enumerate(lines) if _is_header(ln)]
        self._sections = [SectionInfo((), '', '')]
        doc_end = {}                    # header line -> last line of the section's own help
        for n, title in heads:
            block, j = [], n + 1
            while j < len(lines) and lines[j].strip().startswith('#') and not _is_header(lines[j]):
                block.append(_comment_text(lines[j]))
                j += 1
            own = block if _own_block(block, lines, j) else []
            doc_end[n] = n + len(own)
            self._sections.append(SectionInfo((title,), title, _join(own)))

        def section_of(lineno):         # 1-based statement line -> section path
            prev = [title for n, title in heads if n < lineno - 1]
            return (prev[-1],) if prev else ()

        def stop_of(lineno):            # comments above a key stop at its section's header / help
            prev = [n for n, _ in heads if n < lineno - 1]
            return doc_end[prev[-1]] if prev else _first_paragraph_end(lines)

        self._items, self._where = [], {}
        seen = {}
        for node in tree.body:
            if (isinstance(node, ast.AnnAssign) and node.value is not None
                    and isinstance(node.target, ast.Name)):
                targets, value = [node.target], node.value
            elif isinstance(node, ast.Assign) and len(node.targets) == 1:
                targets, value = [node.targets[0]], node.value
            else:
                continue
            tgt = targets[0]
            sec = section_of(node.lineno)
            doc = _key_doc(lines, node.lineno - 1, node.end_lineno - 1, stop_of(node.lineno))
            pairs = []
            if isinstance(tgt, ast.Name):
                pairs = [(tgt.id, value)]
            elif isinstance(tgt, ast.Tuple) and all(isinstance(e, ast.Name) for e in tgt.elts):
                if isinstance(value, ast.Tuple) and len(value.elts) == len(tgt.elts):
                    pairs = [(e.id, v) for e, v in zip(tgt.elts, value.elts)]
                else:
                    pairs = [(e.id, None) for e in tgt.elts]
            whole_line = (len(pairs) == 1 and isinstance(tgt, ast.Name)
                          and self._alone(lines, node))
            for name, vnode in pairs:
                if name.startswith('_'):
                    continue
                literal, val = False, None
                if vnode is not None:
                    try:
                        val, literal = ast.literal_eval(vnode), True
                    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
                        val = ast.get_source_segment(self._t, vnode)
                else:
                    val = ast.get_source_segment(self._t, value)
                if name in seen:
                    first = seen[name]
                    note = f'assigned again on line {node.lineno}: ' + (
                        'that later value wins' if literal else
                        f'{ast.get_source_segment(self._t, node).strip()}')
                    first.note = (first.note + '; ' if first.note else '') + note
                    continue
                it = Item(sec, name, val, doc, editable=literal,
                          note='' if literal else 'computed in the file: edit it in the Text tab',
                          removable=literal and whole_line)
                seen[name] = it
                self._items.append(it)
                if literal:
                    self._where[name] = (_Span(self._char(starts, vnode.lineno, vnode.col_offset),
                                               self._char(starts, vnode.end_lineno, vnode.end_col_offset)),
                                         (node.lineno, node.end_lineno) if whole_line else None)

    @staticmethod
    def _alone(lines, node) -> bool:
        """The statement fills its lines (no `;` neighbours), so the lines can be removed."""
        before = lines[node.lineno - 1][:node.col_offset]
        after = lines[node.end_lineno - 1].encode('utf-8')[node.end_col_offset:].decode('utf-8', 'replace')
        return not before.strip() and (not after.strip() or after.strip().startswith('#'))

    def sections(self) -> list:
        """The sections started by the '### TITLE' lines.

        Returns:
            list[SectionInfo]: the part above the first title (path ()) first, then in the file's order.
        """
        return list(self._sections)

    def items(self) -> list:
        """The names assigned at the top level, those with a leading '_' left out.

        Returns:
            list[Item]: one per name; a computed value is its source text and not editable.
        """
        return list(self._items)

    def set(self, section: tuple, key: str, value: Any):
        """Set a name: its first literal is replaced in place, a new name goes to the end of the file.

        Args:
            section (tuple): not used (one namespace); there for the backends' common interface.
            key (str): the name assigned.
            value (Any): the new value.

        Raises:
            ValueError: the file computes the value.
        """
        if key in self._where:
            span, _ = self._where[key]
            self._t = self._t[:span.start] + self.format_value(value) + self._t[span.end:]
        elif any(it.key == key for it in self._items):
            raise ValueError(f'{key} is computed in the file: edit it in the Text tab')
        else:
            t = self._t if self._t.endswith('\n') or not self._t else self._t + '\n'
            self._t = t + f'{key} = {self.format_value(value)}\n'
        self.load(self._t)

    def remove(self, section: tuple, key: str):
        """Delete the lines of an assignment; nothing happens when the name has no literal value.

        Args:
            section (tuple): not used (one namespace); there for the backends' common interface.
            key (str): the name assigned.

        Raises:
            ValueError: the assignment shares its lines with other names or statements.
        """
        if key not in self._where:
            return
        lines_span = self._where[key][1]
        if lines_span is None:
            raise ValueError(f'{key} shares its line with other names: edit it in the Text tab')
        a, b = lines_span
        lines = self._t.splitlines(keepends=True)
        del lines[a - 1:b]
        self.load(''.join(lines))

    @classmethod
    def format_value(cls, v: Any) -> str:
        """Python literal text, strings in double quotes (as these files are written).

        Args:
            v (Any): the value.

        Returns:
            str: the source text (`repr` for types without a literal).
        """
        if isinstance(v, str):
            return json.dumps(v, ensure_ascii=False)
        if isinstance(v, (bool, type(None))):
            return repr(v)
        if isinstance(v, float):
            if math.isnan(v) or math.isinf(v):
                return f'float({repr(str(v))})'
            return repr(v)
        if isinstance(v, int):
            return repr(v)
        if isinstance(v, list):
            return '[' + ', '.join(cls.format_value(x) for x in v) + ']'
        if isinstance(v, tuple):
            inner = ', '.join(cls.format_value(x) for x in v)
            return f'({inner},)' if len(v) == 1 else f'({inner})'
        if isinstance(v, dict):
            inner = ', '.join(f'{cls.format_value(k)}: {cls.format_value(x)}' for k, x in v.items())
            return '{' + inner + '}'
        if isinstance(v, (set, frozenset)):
            return '{' + ', '.join(cls.format_value(x) for x in v) + '}' if v else 'set()'
        return repr(v)

    @staticmethod
    def parse_value(text: str) -> Any:
        """The value of a Python literal (never run).

        Args:
            text (str): source text of one literal.

        Returns:
            Any: the value.

        Raises:
            ValueError: the text is not a literal.
        """
        try:
            return ast.literal_eval(text.strip())
        except (ValueError, SyntaxError, TypeError) as e:
            raise ValueError(f'not a Python literal: {e}') from None

    @staticmethod
    def check(text: str):
        """Raise ValueError if the text is not valid Python.

        Args:
            text (str): the whole file's text.

        Raises:
            ValueError: a syntax error, with its line number.
        """
        try:
            ast.parse(text)
        except SyntaxError as e:
            raise ValueError(f'line {e.lineno}: {e.msg}') from None


BACKENDS = {'toml': TomlFile, 'py': PyFile}


def backend_for(path, fmt: Optional[str] = None):
    """The backend class for a settings file.

    Args:
        path (str | Path): the file (only its suffix is used).
        fmt (str | None): 'toml' or 'py'; None: from the suffix.

    Returns:
        type: `TomlFile` or `PyFile`.

    Raises:
        ValueError: the suffix is unknown and no format is given.
        KeyError: fmt is not a known format.
    """
    if fmt:
        return BACKENDS[fmt]
    suffix = Path(path).suffix.lower()
    for b in BACKENDS.values():
        if suffix in b.suffixes:
            return b
    raise ValueError(f'unknown settings format for {path} (known: .toml, .py; or give the format)')


# ------------------------------------------------------------------------------------ hints
@dataclass
class Hints:
    """What the file itself cannot say, all optional; patterns match the dotted key path
    ('astrometry.solver', '*.url', 'paths.*'):
      choices   {pattern: [values]}  offered in a drop-down (other values may still be typed)
      paths     {pattern: 'file'|'dir'|'save'}  a Browse button
      secret    [patterns]  masked (also any key named api_key, password, token, ...)
      raw       [patterns]  edited as a literal (a value whose type may change: "auto" or [1, 2])
      readonly  [patterns]; hidden [patterns]
      labels    {pattern: text}   shown instead of the key's name
    Without hints: keys named *_dir / *_folder get a folder button, *_file / *_path / *_csv /
    *_sites a file button, and the quoted words of a string key's help that include its value
    become its choices."""
    choices: dict = field(default_factory=dict)
    paths: dict = field(default_factory=dict)
    secret: list = field(default_factory=list)
    raw: list = field(default_factory=list)
    readonly: list = field(default_factory=list)
    hidden: list = field(default_factory=list)
    labels: dict = field(default_factory=dict)
    guess_choices: bool = True
    guess_paths: bool = True

    @classmethod
    def from_dict(cls, d: Optional[dict]) -> 'Hints':
        """Hints from a dictionary; names that are no hint are ignored.

        Args:
            d (dict | Hints | None): the hints by field name; a `Hints` is returned as it is.

        Returns:
            Hints: the hints (the defaults for None).
        """
        if isinstance(d, Hints):
            return d
        d = dict(d or {})
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})

    @classmethod
    def from_file(cls, path) -> 'Hints':
        """Hints from a TOML file whose top-level keys are the field names.

        Args:
            path (str | Path): the TOML file.

        Returns:
            Hints: the hints.

        Raises:
            OSError: the file cannot be read.
            ValueError: the file is not valid TOML.
        """
        with open(path, 'rb') as f:
            return cls.from_dict(tomllib.load(f))

    @staticmethod
    def _match(patterns, dotted):
        return any(fnmatch.fnmatchcase(dotted, p) for p in patterns)

    @staticmethod
    def _lookup(table: dict, dotted):
        for p, v in table.items():
            if fnmatch.fnmatchcase(dotted, p):
                return v
        return None


# -------------------------------------------------------------------------------- the model
@dataclass
class Row:
    """One setting as the editor shows it."""
    section: tuple
    key: str
    value: Any                      # the file's value, else the default
    default: Any = MISSING          # the template's value
    in_file: bool = False
    doc: str = ''
    editable: bool = True
    removable: bool = True
    note: str = ''
    kind: str = 'str'               # bool int float str path raw
    secret: bool = False
    choices: Optional[list] = None
    path_mode: str = ''             # file dir save
    label: str = ''

    @property
    def path(self) -> tuple:
        """The section's path with the key at its end."""
        return self.section + (self.key,)

    @property
    def dotted(self) -> str:
        """The path joined with dots, as the hints' patterns match it ('astrometry.solver')."""
        return '.'.join(self.path)

    @property
    def changed(self) -> bool:
        """Set in the file to something else than the template's default."""
        return self.in_file and (self.default is MISSING or not _same(self.value, self.default))


def _same(a, b) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return float(a) == float(b)
    return a == b


class Settings:
    """A settings file (and its template) as rows for a form."""

    def __init__(self, path, template=None, hints=None, fmt: Optional[str] = None):
        """Read a settings file and its template.

        Args:
            path (str | Path): the settings file ('~' expanded); it need not exist yet.
            template (str | Path | None): the defaults in the same format; a missing file is ignored.
            hints (Hints | dict | None): what the file cannot say (choices, paths, secrets, ...).
            fmt (str | None): 'toml' or 'py'; None: from the suffix.

        Raises:
            ValueError: unknown format, or a file that is not valid TOML.
            SyntaxError: a file that is not valid Python.
        """
        self.path = Path(path).expanduser()
        self.template = Path(template).expanduser() if template else None
        self.backend = backend_for(self.path, fmt)
        self.hints = Hints.from_dict(hints)
        self.tmpl = None
        if self.template is not None and self.template.is_file():
            self.tmpl = self.backend(self.template.read_text(encoding='utf-8'))
        self.reload()

    # -- file
    def reload(self):
        """Read the file again; changes not saved are lost.

        Raises:
            ValueError: the file is not valid TOML.
            SyntaxError: the file is not valid Python.
        """
        self.exists = self.path.is_file()
        text = self.path.read_text(encoding='utf-8') if self.exists else ''
        self._mtime = self.path.stat().st_mtime_ns if self.exists else None
        self.file = self.backend(text)
        self._saved = text

    @property
    def dirty(self) -> bool:
        """True when there are changes not saved yet."""
        return self.file.text() != self._saved

    def text(self) -> str:
        """The whole file's text with the changes made so far.

        Returns:
            str: the text `save` would write.
        """
        return self.file.text()

    def set_text(self, text: str):
        """The whole file's text (the editor's Text tab); ValueError if it does not parse.

        Args:
            text (str): the new text.

        Raises:
            ValueError: the text does not parse.
        """
        self.backend.check(text)
        self.file = self.backend(text)

    def changed_on_disk(self) -> bool:
        """Whether another program changed, made or deleted the file since it was read or saved here.

        Returns:
            bool: True when its modification time differs from the one remembered.
        """
        now = self.path.stat().st_mtime_ns if self.path.is_file() else None
        return now != self._mtime

    def save(self, force: bool = False, backup: bool = True) -> Path:
        """Write the file: checked to parse first, atomically, its permissions kept (a new file:
        readable by its owner only). backup: the file as it was before this editor's first save
        goes to <file>.bak (same permissions). ConflictError if the file changed on disk since it
        was read, unless force.

        Args:
            force (bool): overwrite the file even if it changed on disk.
            backup (bool): keep the old file as <file>.bak at the first save.

        Returns:
            Path: the file written.

        Raises:
            ConflictError: the file changed on disk since it was read, and not force.
            ValueError: the text does not parse.
            OSError: the file cannot be written.
        """
        text = self.file.text()
        self.backend.check(text)
        if not force and self.changed_on_disk():
            raise ConflictError(f'{self.path} was changed by another program since it was read')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        mode = (self.path.stat().st_mode & 0o777) if self.path.exists() else 0o600
        if backup and self.path.exists() and not getattr(self, '_backed_up', False):
            bak = self.path.with_name(self.path.name + '.bak')
            shutil.copyfile(self.path, bak)
            os.chmod(bak, mode)
            self._backed_up = True
        tmp = self.path.with_name(self.path.name + '.tmp')
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, self.path)
        self._saved = text
        self._mtime = self.path.stat().st_mtime_ns
        self.exists = True
        return self.path

    # -- structure
    def sections(self) -> list:
        """Sections in the template's order, then those only in the file.

        Returns:
            list[SectionInfo]: the sections that hold rows, themselves or in a subsection.
        """
        out, seen = [], set()
        for src in (self.tmpl, self.file):
            if src is None:
                continue
            for s in src.sections():
                if s.path in seen:
                    if not next(o for o in out if o.path == s.path).doc and s.doc:
                        next(o for o in out if o.path == s.path).doc = s.doc
                    continue
                seen.add(s.path)
                out.append(SectionInfo(s.path, s.title, s.doc))
        used = {r.section for r in self.rows()}
        return [s for s in out if any(u[:len(s.path)] == s.path for u in used)
                and (s.path or () in used)]

    def rows(self) -> list:
        """Every setting of the template and the file, hidden ones left out.

        Returns:
            list[Row]: sections and keys in the template's order, then those only in the file.
        """
        flat = self.backend.flat
        ident = (lambda i: i.key) if flat else (lambda i: (i.section, i.key))
        fitems = {ident(i): i for i in self.file.items()}
        titems = {ident(i): i for i in self.tmpl.items()} if self.tmpl else {}
        order = list(titems) + [k for k in fitems if k not in titems]
        sec_order = {}
        for n, sec in enumerate((self.tmpl.sections() if self.tmpl else []) + self.file.sections()):
            sec_order.setdefault(sec.path, n)           # the template's place first
        place = {k: (titems.get(k) or fitems[k]).section for k in order}
        order.sort(key=lambda k: sec_order.get(place[k], len(sec_order)))   # stable: keys keep order
        rows = []
        for k in order:
            f, t = fitems.get(k), titems.get(k)
            src = f or t
            r = Row(section=place[k], key=src.key, value=src.value, default=t.value if t else MISSING,
                    in_file=f is not None, doc=(t.doc if t and t.doc else (f.doc if f else '')),
                    editable=(f.editable if f else t.editable), removable=(f.removable if f else True),
                    note=(f.note if f else t.note))
            if self.tmpl is None:
                r.removable = False                 # without a template a removed key is just gone
            self._classify(r)
            if not self.hints._match(self.hints.hidden, r.dotted):
                rows.append(r)
        return rows

    def row(self, path: tuple) -> Optional[Row]:
        """One setting by its path.

        Args:
            path (tuple): section path + key.

        Returns:
            Row | None: the row, None when there is no such setting (or it is hidden).
        """
        return next((r for r in self.rows() if r.path == tuple(path)), None)

    def _classify(self, r: Row):
        h, d = self.hints, r.dotted
        r.label = h._lookup(h.labels, d) or ''
        name = r.key.lower()
        r.secret = h._match(h.secret, d) or any(s in name for s in SECRET_NAMES)
        if h._match(h.readonly, d):
            r.editable, r.removable = False, False
        if not r.editable:
            r.kind = 'raw'
            return
        ref = r.default if r.default is not MISSING else r.value
        vals = [v for v in (r.value, r.default) if v is not MISSING]
        if h._match(h.raw, d):
            r.kind = 'raw'
        elif all(isinstance(v, bool) for v in vals):
            r.kind = 'bool'
        elif all(isinstance(v, int) and not isinstance(v, bool) for v in vals):
            r.kind = 'int'
        elif all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals):
            r.kind = 'float'
        elif all(isinstance(v, str) for v in vals):
            r.kind = 'str'
        else:
            r.kind = 'raw'
        if r.kind == 'str' and '\n' not in str(ref):
            mode = h._lookup(h.paths, d)
            if mode is None and h.guess_paths and not r.secret:
                if re.search(r'(_dir|_folder|_root|^dir|^folder)$', name):
                    mode = 'dir'
                elif re.search(r'(_file|_path|_csv|_sites|^file|^path|_table)$', name):
                    mode = 'file'
            if mode:
                r.kind, r.path_mode = 'path', mode
            ch = h._lookup(h.choices, d)
            if ch is None and h.guess_choices and not mode:
                ch = guess_choices(r.doc, r.value, r.default)
            r.choices = list(ch) if ch else None

    # -- editing
    def set(self, path: tuple, value: Any):
        """Set a value in the file's text (in memory until `save`).

        Args:
            path (tuple): section path + key.
            value (Any): the new value.

        Raises:
            ValueError: a Python file computes the value.
            TypeError: the value has no TOML form.
        """
        path = tuple(path)
        self.file.set(path[:-1], path[-1], value)

    def reset(self, path: tuple):
        """Back to the template's value: the key leaves the file.

        Args:
            path (tuple): section path + key.

        Raises:
            ValueError: in a Python file the key shares its lines with others.
        """
        path = tuple(path)
        self.file.remove(path[:-1], path[-1])

    def format_value(self, v) -> str:
        """A value as text in the file's language.

        Args:
            v (Any): the value.

        Returns:
            str: the TOML or Python literal.
        """
        return self.backend.format_value(v)

    def parse_value(self, text: str):
        """The value of a literal in the file's language.

        Args:
            text (str): a TOML or Python literal.

        Returns:
            Any: the value.

        Raises:
            ValueError: the text is not a value.
        """
        return self.backend.parse_value(text)


def guess_choices(doc: str, value, default) -> Optional[list]:
    """The quoted words of a key's help when they include its value (and default): the help of
    `method = "mean"  # "mean" (as PyMovie) or "median"` offers mean / median.

    Args:
        doc (str): the key's help text.
        value (Any): the key's value.
        default (Any): the template's value (`MISSING` if none).

    Returns:
        list[str] | None: the words in their order; None with fewer than two, or when the value (the
            default, if the value is no string) is not among them.
    """
    if not doc:
        return None
    words = []
    for m in re.finditer(r'"([\w.+-]{0,24})"', doc):
        if m.group(1) not in words:
            words.append(m.group(1))
    need = [v for v in (value, default) if isinstance(v, str)]
    if len([w for w in words if w]) >= 2 and need and need[0] in words:
        return words
    return None
