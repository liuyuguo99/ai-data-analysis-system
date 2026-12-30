"""反馈与评测接口（CONTRACT §4.6）：/api/feedback* 与 /api/eval*。"""
from __future__ import annotations

from typing import Any, Literal, Optional

from fastapi import APIRouter, Body, Query
from pydantic import BaseModel

from ..feedback import evaluator, service
from .errors import ApiError

feedback_router = APIRouter(prefix="/feedback", tags=["feedback"])
eval_router = APIRouter(prefix="/eval", tags=["eval"])


# ---------------------------------------------------------------------------
# 请求模型
# ---------------------------------------------------------------------------
_ErrorType = Literal["number_wrong", "metric_wrong", "misunderstood", "irrelevant", "other"]
_FeedbackStatus = Literal["open", "fixing", "fixed", "rejected"]
_Behavior = Literal["ask", "explain", "clarify"]
_Granularity = Literal["day", "month", "quarter", "year"]
_Sort = Literal["value_desc", "value_asc"]
_Source = Literal["seed", "feedback"]


class FeedbackCreate(BaseModel):
    qa_id: int
    rating: Literal["up", "down"]
    error_type: Optional[_ErrorType] = None
    note: Optional[str] = None
    correct_value: Optional[str] = None


class FeedbackUpdate(BaseModel):
    status: Optional[_FeedbackStatus] = None
    resolution_note: Optional[str] = None
    error_type: Optional[_ErrorType] = None
    note: Optional[str] = None
    correct_value: Optional[str] = None
    create_eval_case: Optional[bool] = None
    eval_case_id: Optional[str] = None
    expected_override: Optional[dict[str, Any]] = None


class EvalCaseCreate(BaseModel):
    question: str
    expected_behavior: _Behavior
    id: Optional[str] = None
    expected_intent: Optional[str] = None
    expected_metric_id: Optional[str] = None
    expected_candidates: Optional[list[Any]] = None
    expected_terms: Optional[list[Any]] = None
    expected_dimensions: Optional[list[Any]] = None
    expected_filters: Optional[list[Any]] = None
    expected_time_range: Optional[dict[str, Any]] = None
    expected_granularity: Optional[_Granularity] = None
    expected_limit: Optional[int] = None
    expected_sort: Optional[_Sort] = None
    expected_note: Optional[str] = None
    expected_answer: Optional[dict[str, Any]] = None
    expected_sql: Optional[str] = None
    active: bool = True


class EvalCaseUpdate(BaseModel):
    question: Optional[str] = None
    expected_behavior: Optional[_Behavior] = None
    expected_intent: Optional[str] = None
    expected_metric_id: Optional[str] = None
    expected_candidates: Optional[list[Any]] = None
    expected_terms: Optional[list[Any]] = None
    expected_dimensions: Optional[list[Any]] = None
    expected_filters: Optional[list[Any]] = None
    expected_time_range: Optional[dict[str, Any]] = None
    expected_granularity: Optional[_Granularity] = None
    expected_limit: Optional[int] = None
    expected_sort: Optional[_Sort] = None
    expected_note: Optional[str] = None
    expected_answer: Optional[dict[str, Any]] = None
    expected_sql: Optional[str] = None
    active: Optional[bool] = None


class EvalRunRequest(BaseModel):
    mode: str = "rule"
    baseline: bool = False
    case_ids: Optional[list[str]] = None
    include_seed: bool = True
    include_feedback: bool = True


# ---------------------------------------------------------------------------
# /api/feedback
# ---------------------------------------------------------------------------
@feedback_router.post("", status_code=201)
def create_feedback(body: FeedbackCreate) -> dict:
    return service.create_feedback(body.model_dump())


@feedback_router.get("")
def list_feedback(
    rating: Optional[Literal["up", "down"]] = Query(default=None),
    status: Optional[_FeedbackStatus] = Query(default=None),
    qa_id: Optional[int] = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict:
    return service.list_feedback(
        rating=rating, status=status, qa_id=qa_id, limit=limit, offset=offset
    )


@feedback_router.put("/{feedback_id}")
def update_feedback(feedback_id: int, body: FeedbackUpdate) -> dict:
    return service.update_feedback(feedback_id, body.model_dump(exclude_unset=True))


# ---------------------------------------------------------------------------
# /api/eval
# ---------------------------------------------------------------------------
@eval_router.get("/cases")
def list_eval_cases(
    active: Optional[bool] = Query(default=None),
    source: Optional[_Source] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict:
    return service.list_eval_cases(active=active, source=source, limit=limit, offset=offset)


@eval_router.post("/cases", status_code=201)
def create_eval_case(body: EvalCaseCreate) -> dict:
    return service.create_eval_case(body.model_dump(exclude_unset=False))


@eval_router.put("/cases/{case_id}")
def update_eval_case(case_id: str, body: EvalCaseUpdate) -> dict:
    return service.update_eval_case(case_id, body.model_dump(exclude_unset=True))


@eval_router.post("/run", status_code=201)
def run_eval(body: Optional[EvalRunRequest] = None) -> dict:
    payload = body.model_dump(exclude_unset=True) if body is not None else {}
    return evaluator.run_evaluation(payload)


@eval_router.get("/runs")
def list_eval_runs(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict:
    return evaluator.list_eval_runs(limit=limit, offset=offset)


@eval_router.get("/runs/{run_id}")
def get_eval_run(run_id: int) -> dict:
    return evaluator.get_eval_run(run_id)
