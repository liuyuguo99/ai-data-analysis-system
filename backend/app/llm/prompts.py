"""Prompt 文件加载（所有 prompts 统一存放在 backend/app/llm/prompts/，仅用于契约 §11.3 允许的用途）。"""
from __future__ import annotations

from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"


def load_prompt(name: str) -> str:
    """读取 prompt 文本；name 可为带或不带 .txt 后缀的文件名。"""
    filename = name if name.endswith(".txt") else f"{name}.txt"
    path = PROMPTS_DIR / filename
    return path.read_text(encoding="utf-8").strip()
