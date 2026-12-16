"""Cấu hình đọc từ biến môi trường (.env). Đọc lại mỗi lần gọi cfg() để eval có thể
đổi thư mục dữ liệu / tham số giữa các lượt chạy mà không cần khởi động lại."""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None or v == "":
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    llm_provider: str          # "openai" | "mock"
    openai_model: str
    data_dir: Path
    runs_dir: Path
    today: date                # ngày "hôm nay" cố định để eval tái lập được
    max_steps: int             # ngân sách bước của vòng lặp Tool
    rag_top_k: int
    guard_enabled: bool
    verifier_enabled: bool
    tool_transport: str        # "local" | "mcp"
    checkpoint_db: Path


def cfg() -> Settings:
    provider = os.getenv("LLM_PROVIDER", "").strip().lower()
    if not provider:
        provider = "openai" if os.getenv("OPENAI_API_KEY") else "mock"
    data_dir = Path(os.getenv("HELPDESK_DATA_DIR", ROOT / "data"))
    runs_dir = Path(os.getenv("HELPDESK_RUNS_DIR", ROOT / "runs"))
    return Settings(
        llm_provider=provider,
        openai_model=os.getenv("OPENAI_MODEL", "gpt-4.1-mini"),
        data_dir=data_dir,
        runs_dir=runs_dir,
        today=date.fromisoformat(os.getenv("HELPDESK_TODAY", "2026-12-15")),
        max_steps=int(os.getenv("MAX_STEPS", "5")),
        rag_top_k=int(os.getenv("RAG_TOP_K", "3")),
        guard_enabled=_bool("GUARD_ENABLED", True),
        verifier_enabled=_bool("VERIFIER_ENABLED", True),
        tool_transport=os.getenv("TOOL_TRANSPORT", "local").strip().lower(),
        checkpoint_db=Path(os.getenv("CHECKPOINT_DB", runs_dir / "checkpoints.sqlite")),
    )
