from __future__ import annotations

import json

from fastapi import APIRouter, Depends
from sse_starlette.sse import EventSourceResponse

from backend.dependencies.auth import ActorContext, require_roles
from backend.schemas.sql_ops import SQLQueryRequest, SQLQueryResponse
from backend.services.sql_service import SQLAnalyticsService

router = APIRouter(prefix="/sql", tags=["SQL Analytics"])


@router.post("/query", response_model=SQLQueryResponse)
def execute_sql_query(
    body: SQLQueryRequest,
    actor: ActorContext = Depends(require_roles("db_reader", "db_writer", "db_approver", "db_admin")),
) -> SQLQueryResponse:
    return SQLAnalyticsService().run_query(body, actor_id=actor.actor_id)


@router.post("/query/stream")
def stream_sql_query(
    body: SQLQueryRequest,
    actor: ActorContext = Depends(require_roles("db_reader", "db_writer", "db_approver", "db_admin")),
) -> EventSourceResponse:
    svc = SQLAnalyticsService()

    def _event_gen():
        try:
            for item in svc.stream_query(body, actor_id=actor.actor_id):
                yield {
                    "event": item["event"],
                    "data": json.dumps(item["data"], default=str),
                }
        except Exception as exc:
            yield {
                "event": "error",
                "data": json.dumps({"message": str(exc)}),
            }

    return EventSourceResponse(_event_gen())
