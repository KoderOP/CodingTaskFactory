import subprocess

from taskfactory.novelty import check_novelty


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "PATH": "/usr/bin:/bin",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x", "HOME": str(cwd)})


def test_novelty_against_base_and_later_refs(tmp_path):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    (repo / "src" / "core.py").write_text("class BadParameter: pass\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "tag", "1.0.0")
    (repo / "src" / "core.py").write_text("class BadParameter: pass\nclass ByteSize: pass\n")
    _git(repo, "commit", "-qam", "later")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")

    r = check_novelty(repo, "1.0.0", ["Widget", "BadParameter"], offline=True)
    assert r["novel"] is True
    assert r["terms"]["BadParameter"]["exists_at_base"] is True

    r = check_novelty(repo, "1.0.0", ["ByteSize"], offline=True)
    assert r["novel"] is False  # added upstream after the base commit
    assert r["terms"]["ByteSize"]["source_hits"] == ["origin/main:src/core.py"]

    r = check_novelty(repo, "1.0.0", ["BadParameter"], offline=True)
    assert r["novel"] is False
    assert "no distinctive novelty terms" in r["reason"]
