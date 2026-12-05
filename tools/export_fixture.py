"""Turn a hand-made solution into a recorded AI answer for the demo.

This is how the six showcase tasks were recorded (see docs/TECHNICAL.md): the
feature was written by hand in a copy of click, along with its description
and tests. This script turns that into exactly the JSON the build step
expects from an AI, so ``make demo`` can replay it without any API key.

    python tools/export_fixture.py <click copy> <instruction.md> <tests/test_feature_x.py> <out.json>
"""

from __future__ import annotations

import difflib
import json
import subprocess
import sys
from pathlib import Path


def edits_for(base: str, new: str, path: str) -> list[dict[str, str]]:
    a, b = base.splitlines(keepends=True), new.splitlines(keepends=True)
    groups = list(difflib.SequenceMatcher(None, a, b, autojunk=False).get_grouped_opcodes(3))
    edits = []
    current = base
    for group in groups:
        i1, i2 = group[0][1], group[-1][2]
        j1, j2 = group[0][3], group[-1][4]
        ctx = 0
        while True:
            lo_a, hi_a = max(0, i1 - ctx), min(len(a), i2 + ctx)
            lo_b, hi_b = max(0, j1 - ctx), min(len(b), j2 + ctx)
            search = "".join(a[lo_a:hi_a])
            if search and current.count(search) == 1:
                break
            ctx += 1
            if ctx > 60:
                raise SystemExit(f"cannot make a unique search block in {path}")
        replace = "".join(b[lo_b:hi_b])
        current = current.replace(search, replace, 1)
        edits.append({"path": path, "search": search, "replace": replace})
    if current != new:
        raise SystemExit(f"edits do not reproduce {path}")
    return edits


def main() -> None:
    wt, instruction, test_file, out = map(Path, sys.argv[1:5])
    changed = subprocess.run(["git", "diff", "--name-only", "--", "src"], cwd=wt,
                             capture_output=True, text=True, check=True).stdout.split()
    edits = []
    for path in changed:
        base = subprocess.run(["git", "show", f"HEAD:{path}"], cwd=wt, capture_output=True,
                              text=True, check=True).stdout
        edits += edits_for(base, (wt / path).read_text(), path)
    data = {
        "instruction_md": instruction.read_text(),
        "edits": edits,
        "test_file_name": f"tests/{test_file.name}",
        "test_code": test_file.read_text(),
        "notes": "Authored interactively by Claude Code (claude-opus-5-5); see docs/TECHNICAL.md.",
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, indent=1) + "\n")
    print(f"{out}: {len(edits)} edits over {len(changed)} files")


if __name__ == "__main__":
    main()
