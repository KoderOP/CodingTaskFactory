"""Select the most relevant source excerpts for a feature within a size budget.

Small-context mode (e.g. Groq free tier, 8K tokens/minute) cannot send whole
files such as click's ``core.py`` (~37K tokens). Instead the files a proposal
touches are split into AST units - module-level functions, class headers and
individual methods - each unit is scored against the proposal's vocabulary,
and the best units are included verbatim (so search/replace edits can be
copied from them) until the character budget is used.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_STOP = {
    "self", "ctx", "none", "true", "false", "return", "if", "else", "for", "in", "is", "not",
    "and", "or", "the", "a", "an", "of", "to", "def", "class", "str", "int", "bool", "list",
    "dict", "any", "t", "import", "from", "with", "as", "value", "values", "param", "click",
}


@dataclass
class Unit:
    file: str
    name: str  # e.g. "Option.__init__", "Group", "_complete_visible_commands"
    start: int  # 1-based, inclusive (decorators included)
    end: int
    text: str
    score: float = 0.0

    def render(self) -> str:
        return f"### {self.file} lines {self.start}-{self.end} ({self.name})\n{self.text}"


def vocabulary(*texts: str) -> set[str]:
    words: set[str] = set()
    for text in texts:
        for w in _WORD.findall(text):
            for part in [w, *w.split("_"), *re.findall(r"[A-Z][a-z]+|[a-z]+", w)]:
                part = part.lower()
                if len(part) > 2 and part not in _STOP:
                    words.add(part)
    return words


def units(path: Path, rel: str) -> list[Unit]:
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines(keepends=True)
    out: list[Unit] = []

    def span(node: ast.AST) -> tuple[int, int]:
        start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
        return start, node.end_lineno or node.lineno

    def add(name: str, start: int, end: int) -> None:
        out.append(Unit(rel, name, start, end, "".join(lines[start - 1 : end])))

    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            add(node.name, *span(node))
        elif isinstance(node, ast.ClassDef):
            start, end = span(node)
            methods = [m for m in node.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))]
            first = min((span(m)[0] for m in methods), default=end + 1)
            # Class header: signature, docstring and class attributes up to the first method.
            add(node.name, start, max(start, first - 1))
            for m in methods:
                add(f"{node.name}.{m.name}", *span(m))
        elif isinstance(node, (ast.Import, ast.ImportFrom)) and rel.endswith("__init__.py"):
            add("imports", *span(node))
    # Merge consecutive import lines of __init__.py into one unit.
    if rel.endswith("__init__.py"):
        imports = [u for u in out if u.name == "imports"]
        if imports:
            start, end = imports[0].start, imports[-1].end
            out = [u for u in out if u.name != "imports"]
            out.insert(0, Unit(rel, "imports", start, end, "".join(lines[start - 1 : end])))
    return out


def score(unit: Unit, vocab: set[str], must: set[str]) -> float:
    name_words = vocabulary(unit.name)
    body_words = vocabulary(unit.text)
    s = 3.0 * len(name_words & vocab) + 1.0 * len(body_words & vocab)
    if unit.name in must or (unit.name.split(".")[0] in must and unit.name.endswith("__init__")):
        s += 50
    # Prefer compact units: long ones cost budget.
    return s / (1 + len(unit.text) / 4000)


def select(root: Path, files: list[str], texts: list[str], budget_chars: int,
           must: set[str] | None = None) -> str:
    """Return rendered excerpts of ``files`` most relevant to ``texts``."""
    vocab = vocabulary(*texts)
    must = must or set()
    pool: list[Unit] = []
    for rel in files:
        path = root / rel
        if path.is_file() and rel.endswith(".py"):
            pool += units(path, rel)
    for u in pool:
        u.score = score(u, vocab, must)
    chosen: list[Unit] = []
    used = 0
    for u in sorted(pool, key=lambda u: -u.score):
        if u.score <= 0:
            break
        size = len(u.text) + 80
        if used + size > budget_chars:
            continue
        chosen.append(u)
        used += size
    chosen.sort(key=lambda u: (u.file, u.start))
    return "\n".join(u.render() for u in chosen)


def _strip_class_docstring(unit: Unit) -> list[Unit]:
    """Class headers: drop the (often long) docstring but keep everything shown
    verbatim: the ``class`` line(s) and the attribute block become two units."""
    if "." in unit.name or unit.name == "imports":
        return [unit]
    text = unit.text if not unit.text.rstrip().endswith(":") else unit.text + "    pass\n"
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return [unit]
    cls = tree.body[0] if tree.body and isinstance(tree.body[0], ast.ClassDef) else None
    if cls is None or not (cls.body and isinstance(cls.body[0], ast.Expr)
                           and isinstance(cls.body[0].value, ast.Constant)
                           and isinstance(cls.body[0].value.value, str)):
        return [unit]
    doc = cls.body[0]
    lines = unit.text.splitlines(keepends=True)
    head = Unit(unit.file, unit.name, unit.start, unit.start + doc.lineno - 2,
                "".join(lines[: doc.lineno - 1]), unit.score)
    rest_lines = lines[doc.end_lineno :]
    out = [head]
    if "".join(rest_lines).strip():
        out.append(Unit(unit.file, f"{unit.name} attributes", unit.start + doc.end_lineno,
                        unit.end, "".join(rest_lines), unit.score))
    return out


def index(root: Path, files: list[str]) -> str:
    """Compact listing of unit names per file, e.g. ``Option: __init__, get_help_record``."""
    out = []
    for rel in files:
        path = root / rel
        if not (path.is_file() and rel.endswith(".py")):
            continue
        groups: dict[str, list[str]] = {}
        for u in units(path, rel):
            head, _, method = u.name.partition(".")
            groups.setdefault(head, [])
            if method and method not in groups[head]:
                groups[head].append(method)
        parts = [f"{h}: {', '.join(ms)}" if ms else h for h, ms in groups.items()]
        out.append(f"{rel}\n  " + "\n  ".join(parts))
    return "\n".join(out)


def render(root: Path, files: list[str], names: list[str], texts: list[str],
           budget_chars: int) -> tuple[str, list[str]]:
    """Render the named units first (in the given order), then fill the rest of
    the budget with the best-scoring units. Returns (text, unknown names)."""
    pool: dict[str, Unit] = {}
    for rel in files:
        path = root / rel
        if path.is_file() and rel.endswith(".py"):
            for u in units(path, rel):
                pool.setdefault(u.name, u)
    unknown = [n for n in names if n not in pool]
    vocab = vocabulary(*texts)
    for u in pool.values():
        u.score = score(u, vocab, set())
    ordered = [pool[n] for n in names if n in pool]
    ordered += sorted((u for u in pool.values() if u.name not in names and u.score > 0),
                      key=lambda u: -u.score)
    chosen: list[Unit] = []
    used = 0
    for unit in ordered:
        parts = _strip_class_docstring(unit)
        size = sum(len(u.text) + 80 for u in parts)
        if used + size > budget_chars:
            continue
        chosen += parts
        used += size
    chosen.sort(key=lambda u: (u.file, u.start))
    return "\n".join(u.render() for u in chosen), unknown
