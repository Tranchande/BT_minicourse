import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Mỗi test dùng bản sao dữ liệu riêng, LLM mock, không đụng data/ và runs/."""
    shutil.copytree(ROOT / "data", tmp_path / "data")
    monkeypatch.setenv("HELPDESK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HELPDESK_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    from helpdesk import llm
    llm.set_llm(None)
    yield tmp_path
    llm.set_llm(None)
