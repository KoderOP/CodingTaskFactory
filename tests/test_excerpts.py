from taskfactory.excerpts import index, render, select, units

MODULE = '''import os


def helper(x):
    return x + 1


class Widget:
    """A very long docstring.

    It goes on and on.
    """

    kind = "w"

    def __init__(self, name):
        self.name = name

    def render(self):
        return f"<{self.name}>"

    def alias_lookup(self, alias):
        return alias


class Other:
    def unrelated(self):
        pass
'''


def _repo(tmp_path):
    (tmp_path / "src" / "click").mkdir(parents=True)
    (tmp_path / "src" / "click" / "m.py").write_text(MODULE)
    return tmp_path


def test_units_split_classes_into_methods(tmp_path):
    root = _repo(tmp_path)
    names = [u.name for u in units(root / "src/click/m.py", "src/click/m.py")]
    assert names == ["helper", "Widget", "Widget.__init__", "Widget.render",
                     "Widget.alias_lookup", "Other", "Other.unrelated"]
    widget = next(u for u in units(root / "src/click/m.py", "src/click/m.py")
                  if u.name == "Widget.render")
    assert widget.text.startswith("    def render(self):")


def test_index_lists_methods_per_class(tmp_path):
    root = _repo(tmp_path)
    text = index(root, ["src/click/m.py", "src/click/missing.py"])
    assert "Widget: __init__, render, alias_lookup" in text
    assert "  helper" in text


def test_render_named_units_first_and_verbatim(tmp_path):
    root = _repo(tmp_path)
    text, unknown = render(root, ["src/click/m.py"], ["Widget.render", "Nope"], [], 10_000)
    assert unknown == ["Nope"]
    assert "### src/click/m.py lines 19-20 (Widget.render)" in text
    assert '        return f"<{self.name}>"' in text


def test_render_strips_class_docstring_and_respects_budget(tmp_path):
    root = _repo(tmp_path)
    text, _ = render(root, ["src/click/m.py"], ["Widget"], [], 10_000)
    assert "on and on" not in text
    assert "### src/click/m.py lines 8-8 (Widget)\nclass Widget:\n" in text
    assert '(Widget attributes)\n\n    kind = "w"\n' in text
    small, _ = render(root, ["src/click/m.py"], ["Widget.alias_lookup", "Widget.render"], [], 200)
    assert "alias_lookup" in small and "Widget.render)" not in small


def test_select_scores_by_vocabulary(tmp_path):
    root = _repo(tmp_path)
    text = select(root, ["src/click/m.py"], ["command alias lookup"], 300)
    assert "alias_lookup" in text
    assert "unrelated" not in text
