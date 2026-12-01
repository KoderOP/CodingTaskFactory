import ast

from taskfactory.mutate import added_lines, apply_mutant, candidates, pick

PATCH = """diff --git a/src/click/m.py b/src/click/m.py
--- a/src/click/m.py
+++ b/src/click/m.py
@@ -1,2 +1,9 @@
 import os
+def f(x, lo=1):
+    if x < lo and not x == 99:
+        raise ValueError("value is too small here")
+    return x + 2
+
+
+def g():
+    pass
 y = 1
"""

SOURCE = """import os
def f(x, lo=1):
    if x < lo and not x == 99:
        raise ValueError("value is too small here")
    return x + 2


def g():
    pass
y = 1
"""


def test_added_lines():
    assert added_lines(PATCH) == {"src/click/m.py": {2, 3, 4, 5, 6, 7, 8, 9}}


def test_candidates_cover_operators():
    tree = ast.parse(SOURCE)
    ops = {c.operator for c in candidates(tree, {2, 3, 4, 5}, "m.py")}
    assert ops >= {"flip_compare", "swap_boolop", "negate_if", "drop_branch", "drop_not",
                   "change_message", "off_by_one", "return_none"}


def test_unchanged_lines_not_mutated():
    tree = ast.parse(SOURCE)
    assert all(c.line in {9} for c in candidates(tree, {9}, "m.py"))


def test_every_mutant_compiles_and_changes_code():
    tree = ast.parse(SOURCE)
    base = ast.unparse(tree)
    for c in candidates(tree, {2, 3, 4, 5}, "m.py"):
        src = ast.unparse(apply_mutant(tree, c))
        compile(src, "m.py", "exec")
        assert src != base, c
    # the original tree is not modified
    assert ast.unparse(tree) == base


def test_mutant_semantics():
    tree = ast.parse(SOURCE)
    cands = {c.operator: c for c in candidates(tree, {2, 3, 4, 5}, "m.py")}
    ns = {}
    exec(ast.unparse(apply_mutant(tree, cands["return_none"])), ns)
    assert ns["f"](5) is None
    ns = {}
    exec(ast.unparse(apply_mutant(tree, cands["drop_branch"])), ns)
    assert ns["f"](0) == 2


def test_pick_is_deterministic_and_diverse():
    tree = ast.parse(SOURCE)
    cands = candidates(tree, {2, 3, 4, 5}, "m.py")
    a = [(m.operator, m.index) for m in pick(list(cands), "seed", 6)]
    cands = candidates(tree, {2, 3, 4, 5}, "m.py")
    b = [(m.operator, m.index) for m in pick(list(cands), "seed", 6)]
    assert a == b
    assert len({op for op, _ in a}) == 6
