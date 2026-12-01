import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "src" / "taskfactory" / "templates"


@pytest.fixture
def grade_module():
    spec = importlib.util.spec_from_file_location("tf_grade", TEMPLATES / "grade.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
