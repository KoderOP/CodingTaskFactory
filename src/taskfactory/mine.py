"""Step 2 - ``tf mine``: make a summary ("map") of click's code for the AI.

We read click's source with Python's own parser and write down what's in it:
public names, classes and their methods, the options of Command/Group/Option,
the parameter types, decorators and the existing tests. The AI reads this map
when it suggests new features, so it knows what click already has.
Saved to .cache/state/repo_map.json.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

from .config import Paths
from .state import load_prepare
from .util import read_json, run, write_json


def _sig(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    a = fn.args
    parts: list[str] = []
    posonly = [x.arg for x in a.posonlyargs]
    regular = [x.arg for x in a.args]
    parts += posonly + (["/"] if posonly else []) + regular
    if a.vararg:
        parts.append("*" + a.vararg.arg)
    elif a.kwonlyargs:
        parts.append("*")
    parts += [x.arg for x in a.kwonlyargs]
    if a.kwarg:
        parts.append("**" + a.kwarg.arg)
    return f"{fn.name}({', '.join(parts)})"


def _doc1(node: ast.AST) -> str:
    doc = ast.get_docstring(node) or ""
    return doc.strip().split("\n\n")[0].replace("\n", " ")[:200]


def _base_names(cls: ast.ClassDef) -> list[str]:
    out = []
    for b in cls.bases:
        if isinstance(b, ast.Subscript):
            b = b.value
        out.append(ast.unparse(b))
    return out


def analyse_module(path: Path) -> dict[str, Any]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    classes, functions = [], []
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            methods = [
                _sig(m) for m in node.body
                if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
                and (not m.name.startswith("_") or m.name == "__init__")
            ]
            classes.append({
                "name": node.name,
                "bases": _base_names(node),
                "doc": _doc1(node),
                "methods": methods,
                "line": node.lineno,
            })
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            decorators = [ast.unparse(d) for d in node.decorator_list]
            functions.append({"sig": _sig(node), "doc": _doc1(node), "decorators": decorators,
                              "line": node.lineno})
    return {"classes": classes, "functions": functions,
            "lines": len(path.read_text(encoding="utf-8").splitlines())}


def public_exports(init: Path) -> list[str]:
    tree = ast.parse(init.read_text(encoding="utf-8"))
    names = []
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            names += [a.asname or a.name for a in node.names]
    return sorted(set(names))


def init_params(module: dict[str, Any], cls: str) -> list[str]:
    for c in module["classes"]:
        if c["name"] == cls:
            for m in c["methods"]:
                if m.startswith("__init__("):
                    return [x.strip() for x in m[len("__init__("):-1].split(",")][1:]
    return []


def mine(p: Paths) -> dict[str, Any]:
    state = load_prepare(p)
    src = p.click / "src" / "click"
    run(["git", "checkout", "-q", "--detach", state.base_commit], cwd=p.click)
    modules = {f.name: analyse_module(f) for f in sorted(src.glob("*.py"))}

    param_types = sorted(
        c["name"] for m in modules.values() for c in m["classes"]
        if any("ParamType" in b for b in c["bases"]) or c["name"] in {"Choice", "Path", "File"}
    )
    decorators = [f["sig"] for f in modules["decorators.py"]["functions"]]
    formatting = [f["sig"] for f in modules["formatting.py"]["functions"]] + [
        m for c in modules["formatting.py"]["classes"] for m in c["methods"]
    ]
    core = modules["core.py"]
    tests = {}
    for f in sorted((p.click / "tests").rglob("test_*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        tests[str(f.relative_to(p.click))] = sum(
            1 for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")
        )

    repo_map = {
        "repo": state.repo_url,
        "tag": state.tag,
        "base_commit": state.base_commit,
        "public_exports": public_exports(src / "__init__.py"),
        "param_types": param_types,
        "decorators": decorators,
        "context_settings": init_params(core, "Context"),
        "command_init": init_params(core, "Command"),
        "group_init": init_params(core, "Group"),
        "parameter_init": init_params(core, "Parameter"),
        "option_init": init_params(core, "Option"),
        "formatting": formatting,
        "shell_completion": [c["name"] for c in modules["shell_completion.py"]["classes"]]
        + [f["sig"] for f in modules["shell_completion.py"]["functions"]],
        "modules": modules,
        "tests": tests,
        "existing_test_count": len(read_json(p.state / "pass_to_pass.json")),
    }
    write_json(p.state / "repo_map.json", repo_map)
    return repo_map


def compact_map(repo_map: dict[str, Any]) -> dict[str, Any]:
    """A shorter version of the map to send to the AI."""
    keep = {k: v for k, v in repo_map.items() if k not in ("modules", "tests")}
    keep["modules"] = {
        name: {
            "classes": {c["name"]: {"bases": c["bases"], "doc": c["doc"], "methods": c["methods"]}
                        for c in m["classes"]},
            "functions": [f["sig"] for f in m["functions"]],
        }
        for name, m in repo_map["modules"].items()
    }
    keep["test_files"] = sorted(repo_map["tests"])
    return keep


def slim_map(repo_map: dict[str, Any]) -> dict[str, Any]:
    """The shortest version, for providers with small request limits."""
    keep = {k: repo_map[k] for k in (
        "tag", "public_exports", "param_types", "decorators", "context_settings",
        "command_init", "group_init", "parameter_init", "option_init", "shell_completion",
    )}
    keep["classes_by_module"] = {
        name: [c["name"] for c in m["classes"]]
        for name, m in repo_map["modules"].items() if m["classes"]
    }
    return keep
