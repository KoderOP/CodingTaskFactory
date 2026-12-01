from taskfactory.similarity import THRESHOLD, api_tokens, fingerprint, jaccard, matrix, similarity


def test_api_tokens_split_identifiers():
    assert api_tokens(["click.ByteSize", "Option.conflicts_with"]) == {
        "byte", "size", "option", "conflicts"}


def test_jaccard():
    assert jaccard({"a"}, {"a"}) == 1.0
    assert jaccard({"a"}, {"b"}) == 0.0
    assert jaccard(set(), set()) == 1.0
    assert jaccard(set(), set(), empty=0.0) == 0.0


def test_identical_tasks_are_duplicates():
    a = fingerprint("param-types", ["src/click/types.py"], ["click.ByteSize"], "parse sizes")
    assert similarity(a, a) == 1.0


def test_wording_variant_is_near_duplicate():
    a = fingerprint("param-types", ["src/click/types.py"], ["click.ByteSize"],
                    "convert human readable strings with unit suffix into integers, inclusive bounds")
    b = fingerprint("param-types", ["src/click/types.py"], ["click.Duration"],
                    "convert human readable strings with unit suffix into timedelta, inclusive bounds")
    assert similarity(a, b) >= THRESHOLD


def test_different_areas_are_not_duplicates():
    a = fingerprint("help-formatting", ["src/click/core.py"], ["Option.help_group"], "help sections")
    b = fingerprint("value-sources", ["src/click/core.py"], ["Parameter.envvar_file"], "read file")
    assert similarity(a, b) < THRESHOLD


def test_matrix_pairs():
    fps = {k: fingerprint(k, [], [k]) for k in ("a", "b", "c")}
    rows = matrix(fps)
    assert len(rows) == 3
    assert all(not r["near_duplicate"] for r in rows)
