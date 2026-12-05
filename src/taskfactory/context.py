"""Everything one ``tf`` command needs: its run folder, the AI client and an event log."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import Paths, paths
from .llm import LLM
from .util import now_iso, utc_stamp, write_json


@dataclass
class RunContext:
    p: Paths
    run_dir: Path
    events: list[dict[str, Any]] = field(default_factory=list)
    _llm: LLM | None = None

    @classmethod
    def create(cls, run_id: str | None = None) -> RunContext:
        p = paths()
        p.ensure()
        run_dir = p.runs / (run_id or os.environ.get("TF_RUN_ID") or utc_stamp())
        run_dir.mkdir(parents=True, exist_ok=True)
        return cls(p=p, run_dir=run_dir)

    @property
    def llm(self) -> LLM:
        if self._llm is None:
            self._llm = LLM(self.run_dir / "llm", replay_dir=self.p.fixtures)
        return self._llm

    def event(self, stage: str, task: str | None, status: str, **data: Any) -> None:
        self.events.append({"time": now_iso(), "stage": stage, "task": task,
                            "status": status, **data})
        write_json(self.run_dir / "events.json", self.events)
