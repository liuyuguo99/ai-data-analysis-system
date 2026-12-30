"""AI 问数接口：POST /api/nlq/ask、GET /api/nlq/history、GET /api/nlq/{qa_id}（CONTRACT §4.4）。"""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Query
from pydantic import BaseModel

from ..nlq import service
from .errors import ApiError

router = APIRouter(prefix="/nlq", tags=["nlq"])


class AskRequest(BaseModel):
    question: str
    mode: Literal["auto", "rule", "llm"] = "auto"


@router.post("/ask")
def ask(body: AskRequest) -> dict:
    return service.ask_question(body.question, body.mode)


@router.get("/history")
def history(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    answer_type: Optional[Literal["answer", "clarification"]] = None,
    feedback_status: Optional[Literal["up", "down"]] = None,
) -> dict:
    return service.list_history(
        limit=limit,
        offset=offset,
        answer_type=answer_type,
        feedback_status=feedback_status,
    )


@router.get("/{qa_id}")
def get_qa(qa_id: int) -> dict:
    answer = service.get_answer(qa_id)
    if answer is None:
        raise ApiError("QA_NOT_FOUND", f"问答历史不存在：{qa_id}", 404)
    return answer
