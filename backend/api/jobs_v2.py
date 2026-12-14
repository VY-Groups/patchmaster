"""Patch Jobs API — tracks all patch operations in PostgreSQL."""

from datetime import datetime


def _utcnow():
    """Timezone-aware UTC now as naive datetime for DB storage."""
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).replace(tzinfo=None)


import asyncio
import os
from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, func, desc, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from typing import List, Optional

from database import get_db
from database import async_session
from auth import get_current_user, require_role
from license import get_license_info
from models.db_models import PatchJob, Host, JobStatus, PatchAction, UserRole, User

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


class JobOut(BaseModel):
    id: int
    host_id: int
    host_name: str = ""
    host_ip: str = ""
    action: str
    status: str
    packages: list = []
    dry_run: bool
    auto_snapshot: bool
    auto_rollback: bool
    result: Optional[dict] = None
    output: str = ""
    initiated_by: str
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


class JobCreate(BaseModel):
    host_id: int
    action: str = "server_patch"
    packages: List[str] = []
    hold_packages: List[str] = []
    dry_run: bool = False
    auto_snapshot: bool = True
    auto_rollback: bool = True


class JobUpdate(BaseModel):
    status: Optional[str] = None
    result: Optional[dict] = None
    output: Optional[str] = None


def _job_scope(user: User):
    # Users have no tenant membership field yet. Only the platform admin
    # may see tenant-assigned hosts until explicit membership is implemented.
    if user.role == UserRole.admin:
        return true()
    return PatchJob.host.has(Host.tenant_id.is_(None))


def _host_scope(user: User):
    return true() if user.role == UserRole.admin else Host.tenant_id.is_(None)


def _job_to_out(job: PatchJob) -> dict:
    d = {c.name: getattr(job, c.name) for c in job.__table__.columns}
    d["action"] = job.action.value if job.action else ""
    d["status"] = job.status.value if job.status else ""
    d["host_name"] = job.host.hostname if job.host else ""
    d["host_ip"] = job.host.ip if job.host else ""
    return d


@router.get("/")
async def list_jobs(
    status: Optional[str] = None,
    host_id: Optional[int] = None,
    page: int = Query(1, ge=1, description="Page number (1-indexed)"),
    per_page: int = Query(50, ge=1, le=200, description="Items per page"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    q = (
        select(PatchJob)
        .options(selectinload(PatchJob.host))
        .where(_job_scope(user))
        .order_by(desc(PatchJob.created_at))
    )
    if status:
        try:
            q = q.where(PatchJob.status == JobStatus(status))
        except ValueError:
            raise HTTPException(
                400,
                f"Invalid status '{status}'. Valid values: {[s.value for s in JobStatus]}",
            )
    if host_id:
        q = q.where(PatchJob.host_id == host_id)

    # Get total count
    count_q = select(func.count()).select_from(q.subquery())
    total = await db.scalar(count_q) or 0

    # Apply pagination
    q = q.offset((page - 1) * per_page).limit(per_page)
    result = await db.execute(q)
    items = [_job_to_out(j) for j in result.scalars().all()]
    return {
        "items": items,
        "total": total,
        "page": page,
        "per_page": per_page,
        "pages": max(1, (total + per_page - 1) // per_page),
    }


@router.get("/stats")
async def job_stats(
    db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)
):
    total = await db.scalar(select(func.count(PatchJob.id)).where(_job_scope(user)))
    running = await db.scalar(
        select(func.count(PatchJob.id)).where(_job_scope(user)).where(PatchJob.status == JobStatus.running)
    )
    success = await db.scalar(
        select(func.count(PatchJob.id)).where(_job_scope(user)).where(PatchJob.status == JobStatus.success)
    )
    failed = await db.scalar(
        select(func.count(PatchJob.id)).where(_job_scope(user)).where(PatchJob.status == JobStatus.failed)
    )
    pending = await db.scalar(
        select(func.count(PatchJob.id)).where(_job_scope(user)).where(PatchJob.status == JobStatus.pending)
    )
    rolled_back = await db.scalar(
        select(func.count(PatchJob.id)).where(_job_scope(user)).where(PatchJob.status == JobStatus.rolled_back)
    )
    return {
        "total": total,
        "running": running,
        "success": success,
        "failed": failed,
        "pending": pending,
        "rolled_back": rolled_back,
    }


@router.get("/{job_id}", response_model=JobOut)
async def get_job(
    job_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(PatchJob)
        .options(selectinload(PatchJob.host))
        .where(PatchJob.id == job_id, _job_scope(user))
    )
    job = result.scalar_one_or_none()
    if not job:
        raise HTTPException(404, "Job not found")
    return _job_to_out(job)


@router.post("/", response_model=JobOut)
async def create_job(
    body: JobCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(UserRole.admin, UserRole.operator)),
):
    # Lock host row to prevent concurrent jobs on same host
    result = await db.execute(
        select(Host).where(Host.id == body.host_id, _host_scope(user)).with_for_update()
    )
    host = result.scalar_one_or_none()
    if not host:
        raise HTTPException(404, "Host not found")
    _ensure_patch_license_for_host(host)
    try:
        action = PatchAction(body.action)
    except ValueError:
        raise HTTPException(422, "Invalid patch action") from None

    job = PatchJob(
        host_id=body.host_id,
        action=action,
        status=JobStatus.pending,
        packages=body.packages,
        hold_packages=body.hold_packages,
        dry_run=body.dry_run,
        auto_snapshot=body.auto_snapshot,
        auto_rollback=body.auto_rollback,
        initiated_by=user.username,
    )
    db.add(job)
    await db.flush()
    await db.refresh(job)
    # Eagerly load host
    result = await db.execute(
        select(PatchJob)
        .options(selectinload(PatchJob.host))
        .where(PatchJob.id == job.id)
    )
    job = result.scalar_one()
    return _job_to_out(job)


@router.delete("/{job_id}")
async def delete_job(
    job_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(UserRole.admin)),
):
    result = await db.execute(select(PatchJob).where(PatchJob.id == job_id, _job_scope(user)).with_for_update())
    job = result.scalar_one_or_none()
    if not job:
        raise HTTPException(404, "Job not found")
    if job.status in {JobStatus.pending, JobStatus.scheduled, JobStatus.running}:
        raise HTTPException(409, "Active patch jobs cannot be deleted")
    await db.delete(job)
    await db.commit()
    return {"ok": True}


async def update_job(
    job_id: int,
    body: JobUpdate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(UserRole.admin, UserRole.operator)),
):
    # Use FOR UPDATE to prevent transaction locks
    result = await db.execute(
        select(PatchJob)
        .options(selectinload(PatchJob.host))
        .where(PatchJob.id == job_id, _job_scope(user))
        .with_for_update()
    )
    job = result.scalar_one_or_none()
    if not job:
        raise HTTPException(404, "Job not found")

    if body.status:
        try:
            job.status = JobStatus(body.status)
        except ValueError:
            raise HTTPException(400, "Invalid status")
    if body.result is not None:
        job.result = body.result
    if body.output is not None:
        job.output = body.output

    # BUG-001 FIX: Set completed_at and fire notifications BEFORE commit
    # This ensures all side effects complete before transaction is committed
    status = job.status
    host = job.host

    if status in [JobStatus.success, JobStatus.failed]:
        job.completed_at = _utcnow()
        # Fire notifications synchronously before commit to ensure consistency
        if status == JobStatus.failed:
            from api.notifications import notify_system_event

            try:
                await notify_system_event(
                    "job_failed",
                    f"Patch Job Failed: {host.hostname}",
                    f"Job #{job_id} failed on {host.ip}. Click to view details.",
                    f"/jobs/{job_id}",
                )
            except Exception:
                pass  # Don't fail the update if notification fails
        elif status == JobStatus.success:
            from api.notifications import notify_system_event

            try:
                await notify_system_event(
                    "job_success",
                    f"Patch Job Completed: {host.hostname}",
                    f"Job #{job_id} completed successfully.",
                    f"/jobs/{job_id}",
                )
            except Exception:
                pass  # Don't fail the update if notification fails

    # Commit once after all side effects are complete
    await db.commit()
    await db.refresh(job)
    return _job_to_out(job)


def _ensure_patch_license_for_host(host: Host):
    """License gate per-OS patching."""
    license_info = get_license_info()
    if not (license_info.get("valid") is True and license_info.get("activated") is True
            and license_info.get("expired") is False):
        raise HTTPException(403, "Active patching license required")
    features = set(license_info.get("features") or [])
    os_name = (host.os or "").lower()
    if "windows" in os_name:
        if "windows_patching" not in features:
            raise HTTPException(
                403, "Windows patching not permitted by current license tier."
            )
    else:
        if "linux_patching" not in features:
            raise HTTPException(
                403, "Linux/Unix patching not permitted by current license tier."
            )


@router.get("/status/{job_id}")
async def get_job_status(
    job_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    # Reading status must not change durable job state. The execution
    # owner, not a polling UI, decides when a pending job has expired.
    return await get_job(job_id, db=db, user=user)


@router.post("/{job_id}/rollback", response_model=JobOut)
async def rollback_job(
    job_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(UserRole.admin, UserRole.operator)),
):
    """Refuse unbound rollback requests instead of guessing a snapshot name."""
    job = (await db.execute(select(PatchJob).where(
        PatchJob.id == job_id, _job_scope(user)
    ))).scalar_one_or_none()
    if job is None:
        raise HTTPException(404, "Job not found")
    # Legacy jobs do not carry a trusted pre-patch snapshot receipt or an
    # independent recovery approval. A numeric job ID is not a restore point.
    # Do not perform remote mutation or mark the source job as rolled back.
    raise HTTPException(409, "Verified restore point and recovery authorization required")


@router.websocket("/ws/job/{job_id}")
async def job_status_ws(websocket: WebSocket, job_id: str):
    await websocket.accept()
    # F5: job status streams host/patch data - authenticate like /api/notifications/ws.
    from api.notifications import _resolve_websocket_user

    user = await _resolve_websocket_user(websocket)
    if not user:
        await websocket.close(code=4401)
        return
    if not job_id.isdigit():
        await websocket.send_json({"error": "Invalid job ID"})
        await websocket.close()
        return
    async with async_session() as session:
        try:
            async with asyncio.timeout(300):
                while True:
                    result = await session.execute(
                        select(PatchJob)
                        .options(selectinload(PatchJob.host))
                        .where(PatchJob.id == int(job_id), _job_scope(user))
                        .execution_options(populate_existing=True)
                    )
                    job = result.scalar_one_or_none()
                    if not job:
                        await websocket.send_json({"error": "Job not found"})
                        break
                    await websocket.send_json(_job_to_out(job))
                    await session.commit()
                    if job.status in [
                        JobStatus.success,
                        JobStatus.failed,
                        JobStatus.rolled_back,
                        JobStatus.aborted,
                    ]:
                        break
                    await asyncio.sleep(2)
        except asyncio.TimeoutError:
            await websocket.send_json(
                {"error": "WebSocket timeout after 5 minutes of inactivity"}
            )
        except Exception:
            pass
        finally:
            await websocket.close()
