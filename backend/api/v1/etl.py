from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse
from sse_starlette.sse import EventSourceResponse

from backend.dependencies.auth import ActorContext, require_roles
from backend.schemas.etl import (
    DatasetInfo,
    DatasetPreviewResponse,
    ETLExtractRequest,
    ETLJobCreatedResponse,
    ETLJobStatusResponse,
    ETLTransformRequest,
)
from backend.services.etl_job_service import ETLJobService

router = APIRouter(prefix="/etl", tags=["ETL Pipeline"])


@router.post("/extract", response_model=ETLJobCreatedResponse)
def start_extract(
    body: ETLExtractRequest,
    actor: ActorContext = Depends(require_roles("db_writer", "db_admin")),
) -> ETLJobCreatedResponse:
    job_id = ETLJobService().start_extract_job(body, actor_id=actor.actor_id)
    return ETLJobCreatedResponse(job_id=job_id, job_type="EXTRACT", status="QUEUED")


@router.post("/transform", response_model=ETLJobCreatedResponse)
def start_transform(
    body: ETLTransformRequest,
    actor: ActorContext = Depends(require_roles("db_writer", "db_admin")),
) -> ETLJobCreatedResponse:
    job_id = ETLJobService().start_transform_job(body, actor_id=actor.actor_id)
    return ETLJobCreatedResponse(job_id=job_id, job_type="TRANSFORM", status="QUEUED")


@router.get("/datasets", response_model=list[DatasetInfo])
def list_datasets(
    _actor: ActorContext = Depends(require_roles("db_reader", "db_writer", "db_approver", "db_admin")),
) -> list[DatasetInfo]:
    return ETLJobService().list_datasets()


@router.get("/datasets/{dataset_id}/preview", response_model=DatasetPreviewResponse)
def preview_dataset(
    dataset_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    _actor: ActorContext = Depends(require_roles("db_reader", "db_writer", "db_approver", "db_admin")),
) -> DatasetPreviewResponse:
    return ETLJobService().preview_dataset(dataset_id, limit=limit)


@router.get("/datasets/{dataset_id}/download")
def download_dataset(
    dataset_id: str,
    _actor: ActorContext = Depends(require_roles("db_reader", "db_writer", "db_approver", "db_admin")),
) -> FileResponse:
    info, abs_path = ETLJobService().get_dataset_path(dataset_id)
    return FileResponse(path=str(abs_path), filename=info.name)


@router.get("/jobs/{job_id}/status", response_model=ETLJobStatusResponse)
def get_job_status(
    job_id: str,
    _actor: ActorContext = Depends(require_roles("db_reader", "db_writer", "db_approver", "db_admin")),
) -> ETLJobStatusResponse:
    return ETLJobService().get_job_status(job_id)


@router.get("/jobs/{job_id}/stream")
async def stream_job_status(
    job_id: str,
    _actor: ActorContext = Depends(require_roles("db_reader", "db_writer", "db_approver", "db_admin")),
) -> EventSourceResponse:
    svc = ETLJobService()

    async def _gen():
        last_step = None
        for _ in range(180):
            status_obj = svc.get_job_status(job_id)
            if status_obj.current_step != last_step:
                last_step = status_obj.current_step
                yield {"event": "step", "data": json.dumps(status_obj.model_dump())}
            if status_obj.status in ("COMPLETED", "FAILED"):
                yield {"event": "done", "data": json.dumps(status_obj.model_dump())}
                return
            await asyncio.sleep(0.5)

    return EventSourceResponse(_gen())
