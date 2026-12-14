from datetime import datetime, timezone
import secrets
import time

def _utcnow():
    """Timezone-aware UTC now as naive datetime for DB storage."""
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).replace(tzinfo=None)
from typing import Optional
import os

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import desc, func, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from api.ops_queue import enqueue_operation
from auth import require_role
from database import async_session, get_db
from evidence import create_bundle
from recovery_attestation import (CHALLENGE_TTL, isolated_target_ids, trusted_verifier, verify_receipt, verified_run)
from models.db_models import (
    AuditLog,
    BackupConfig,
    BackupLog,
    Host,
    JobStatus,
    RestoreDrillRun,
    User,
    UserRole,
)

router = APIRouter(prefix="/api/restore-drills", tags=["restore-drills"])


def _host_scope(user: User):
    return true() if user.role == UserRole.admin else Host.tenant_id.is_(None)


def _run_scope(user: User):
    return RestoreDrillRun.host.has(_host_scope(user))

AGENT_PORT = 8080
_GLOBAL_AGENT_API_TOKEN = os.environ.get("AGENT_API_TOKEN", "").strip()

def _agent_auth_headers(host=None) -> dict:
    token = (getattr(host, "agent_token", None) or "").strip() if host else ""
    if not token:
        token = _GLOBAL_AGENT_API_TOKEN
    return {"Authorization": f"Bearer {token}"} if token else {}


class RestoreDrillRequest(BaseModel):
    config_id: int
    backup_log_id: Optional[int] = None
    target_path: Optional[str] = None
    target_rto_minutes: Optional[float] = None
    target_rpo_minutes: Optional[float] = None


class RestoreDrillRunOut(BaseModel):
    id: int
    config_id: int
    host_id: int
    backup_log_id: Optional[int] = None
    status: str
    requested_by: str
    target_path: str
    target_rto_minutes: Optional[float] = None
    target_rpo_minutes: Optional[float] = None
    actual_rto_seconds: Optional[float] = None
    actual_rpo_minutes: Optional[float] = None
    within_sla: Optional[bool] = None
    summary: dict
    queue_job_id: str
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    created_at: datetime
    updated_at: Optional[datetime] = None
    model_config = ConfigDict(from_attributes=True)


def _run_out(run: RestoreDrillRun) -> RestoreDrillRunOut:
    return RestoreDrillRunOut(
        id=run.id,
        config_id=run.config_id,
        host_id=run.host_id,
        backup_log_id=run.backup_log_id,
        status=run.status.value if hasattr(run.status, "value") else str(run.status),
        requested_by=run.requested_by or "",
        target_path=run.target_path or "",
        target_rto_minutes=run.target_rto_minutes,
        target_rpo_minutes=run.target_rpo_minutes,
        actual_rto_seconds=run.actual_rto_seconds,
        actual_rpo_minutes=run.actual_rpo_minutes,
        within_sla=run.within_sla,
        summary=run.summary or {},
        queue_job_id=run.queue_job_id or "",
        started_at=run.started_at,
        completed_at=run.completed_at,
        created_at=run.created_at,
        updated_at=run.updated_at,
    )


async def _select_backup_log(session: AsyncSession, config_id: int, backup_log_id: Optional[int]) -> BackupLog:
    if backup_log_id:
        row = (
            await session.execute(
                select(BackupLog).where(BackupLog.id == backup_log_id, BackupLog.config_id == config_id)
            )
        ).scalar_one_or_none()
        if not row:
            raise HTTPException(status_code=404, detail="Backup log not found")
        if row.status != JobStatus.success:
            raise HTTPException(status_code=409, detail="Selected backup has not completed successfully")
        return row
    latest = (
        await session.execute(
            select(BackupLog)
            .where(BackupLog.config_id == config_id, BackupLog.status == JobStatus.success)
            .order_by(desc(BackupLog.started_at))
            .limit(1)
        )
    ).scalar_one_or_none()
    if not latest:
        raise HTTPException(status_code=404, detail="No successful backup log available for restore drill")
    return latest


async def _run_restore_drill(drill_id: int) -> dict:
    """Refuse legacy destructive execution and preserve old results."""
    async with async_session() as session:
        run = await session.get(RestoreDrillRun, drill_id, with_for_update=True)
        if not run:
            return {"status": "missing_run", "drill_id": drill_id}
        if run.status in {JobStatus.pending, JobStatus.running}:
            run.status = JobStatus.failed
            run.summary = {"error": "isolated_verified_recovery_required"}
            run.completed_at = _utcnow()
            run.within_sla = None
            await session.commit()
        return {"status": "failed", "drill_id": drill_id, "reason": "isolated_verified_recovery_required"}


@router.post("/run")
async def launch_restore_drill(
    body: RestoreDrillRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.admin, UserRole.operator)),
):
    # Never restore into the protected source or arbitrary caller paths.
    # This legacy API has no isolated recovery destination or trusted proof.
    raise HTTPException(409, "Isolated recovery target and verified recovery authority required")


class RecoveryChallengeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    config_id: int = Field(gt=0)
    backup_log_id: int = Field(gt=0)
    target_host_id: int = Field(gt=0)
    artifact_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    target_rto_minutes: Optional[float] = Field(default=None, gt=0, le=10080, allow_inf_nan=False)
    target_rpo_minutes: Optional[float] = Field(default=None, gt=0, le=525600, allow_inf_nan=False)


class RecoveryReceiptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    body: dict
    signature: str = Field(min_length=80, max_length=100)


def _epoch(value: datetime) -> int:
    return int(value.replace(tzinfo=timezone.utc).timestamp()) if value.tzinfo is None else int(value.timestamp())


async def _challenge_run(db, run_id):
    run = await db.get(RestoreDrillRun, run_id, with_for_update=True)
    if not run or run.status != JobStatus.pending:
        raise HTTPException(409, "No pending recovery challenge")
    challenge = (run.summary or {}).get("challenge")
    if not isinstance(challenge, dict) or challenge.get("run_id") != run_id:
        raise HTTPException(409, "Recovery challenge unavailable")
    if int(time.time()) >= challenge.get("expires_at", 0):
        raise HTTPException(409, "Recovery challenge expired")
    return run, dict(challenge)


async def _revalidate_recovery_binding(db, challenge):
    config = await db.get(BackupConfig, challenge["config_id"])
    log = await db.get(BackupLog, challenge["backup_log_id"])
    source = await db.get(Host, challenge["source_host_id"])
    target = await db.get(Host, challenge["target_host_id"])
    try:
        allowed = isolated_target_ids()
        trusted_verifier()
    except ValueError:
        raise HTTPException(503, "Recovery authority or isolation configuration unavailable") from None
    if (not config or not log or not source or not target
            or config.host_id != source.id or log.config_id != config.id
            or log.status != JobStatus.success or not log.completed_at
            or _epoch(log.completed_at) != challenge["backup_completed_at"]
            or config.backup_type.value not in {"full_system", "vm"}
            or target.id not in allowed or target.id == source.id
            or target.ip == source.ip or target.tenant_id != source.tenant_id
            or source.tenant_id != challenge["tenant_id"]
            or not source.agent_id or not target.agent_id or source.agent_id == target.agent_id
            or source.agent_id != challenge["source_agent_id"]
            or target.agent_id != challenge["target_agent_id"]):
        raise HTTPException(409, "Recovery source, backup or isolated target changed")
    return source


@router.post("/attestation-challenges", status_code=201)
async def create_recovery_challenge(
    body: RecoveryChallengeRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.admin)),
):
    config = await db.get(BackupConfig, body.config_id)
    if not config:
        raise HTTPException(404, "Backup config not found")
    log = await _select_backup_log(db, config.id, body.backup_log_id)
    source = await db.get(Host, config.host_id)
    target = await db.get(Host, body.target_host_id)
    if not source or not target or not log.completed_at:
        raise HTTPException(409, "Recovery source, backup or isolated target unavailable")
    issued = int(time.time())
    challenge = {
        "version": 1, "nonce": secrets.token_hex(32), "requester_id": current_user.id,
        "source_host_id": source.id, "source_agent_id": source.agent_id,
        "target_host_id": target.id, "target_agent_id": target.agent_id,
        "tenant_id": source.tenant_id, "config_id": config.id, "backup_log_id": log.id,
        "backup_completed_at": _epoch(log.completed_at), "artifact_sha256": body.artifact_sha256,
        "issued_at": issued, "expires_at": issued + CHALLENGE_TTL,
        "target_rto_minutes": body.target_rto_minutes, "target_rpo_minutes": body.target_rpo_minutes,
    }
    await _revalidate_recovery_binding(db, challenge)
    run = RestoreDrillRun(config_id=config.id, host_id=source.id, backup_log_id=log.id,
                          status=JobStatus.pending, requested_by=current_user.username,
                          target_path="", target_rto_minutes=body.target_rto_minutes,
                          target_rpo_minutes=body.target_rpo_minutes, summary={})
    db.add(run)
    await db.flush()
    challenge["run_id"] = run.id
    run.summary = {"challenge": challenge, "attestation_state": "awaiting_independent_approval"}
    await db.commit()
    return {"run_id": run.id, "state": "awaiting_independent_approval", "challenge": challenge}


@router.post("/attestation-challenges/{run_id}/approve")
async def approve_recovery_challenge(
    run_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.admin)),
):
    run, challenge = await _challenge_run(db, run_id)
    if challenge.get("approver_id") is not None or current_user.id == challenge["requester_id"]:
        raise HTTPException(403, "Independent approval required; challenge already approved or self-approval")
    requester = await db.get(User, challenge["requester_id"])
    if not requester or not requester.is_active or requester.role != UserRole.admin:
        raise HTTPException(409, "Requester no longer authorized")
    await _revalidate_recovery_binding(db, challenge)
    challenge.update(approver_id=current_user.id, approved_at=int(time.time()))
    run.summary = {"challenge": challenge, "attestation_state": "awaiting_external_verification"}
    await db.commit()
    return {"run_id": run.id, "state": "awaiting_external_verification", "challenge": challenge}


@router.post("/attestation-challenges/{run_id}/receipt")
async def submit_recovery_receipt(
    run_id: int,
    body: RecoveryReceiptRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.admin)),
):
    run, challenge = await _challenge_run(db, run_id)
    receipt = body.model_dump()
    if not verify_receipt(challenge, receipt, require_submission_window=True):
        raise HTTPException(409, "Recovery receipt invalid, incomplete or expired")
    for user_id in (challenge["requester_id"], challenge["approver_id"]):
        actor = await db.get(User, user_id)
        if not actor or not actor.is_active or actor.role != UserRole.admin:
            raise HTTPException(409, "Recovery authorization no longer valid")
    source = await _revalidate_recovery_binding(db, challenge)
    # Receipt records independent observed recovery; this endpoint never
    # invokes the backup restore API or sends a mutation to the source.
    observation = receipt["body"]
    rto_seconds = float(observation["completed_at"] - observation["started_at"])
    rpo_minutes = float(observation["started_at"] - observation["recovered_data_at"]) / 60
    rto_target = challenge.get("target_rto_minutes")
    rpo_target = challenge.get("target_rpo_minutes")
    within = None if rto_target is None and rpo_target is None else (
        (rto_target is None or rto_seconds <= rto_target * 60)
        and (rpo_target is None or rpo_minutes <= rpo_target)
    )
    try:
        await create_bundle(db, job_id=f"restore:{run.id}",
                            tenant_id=str(source.tenant_id) if source.tenant_id is not None else None,
                            items=[{"step": "recovery", "kind": "independent_attestation", "payload": receipt}],
                            require_signature=True)
    except ValueError:
        raise HTTPException(503, "Evidence signing authority unavailable") from None
    run.status = JobStatus.success
    run.started_at = datetime.fromtimestamp(observation["started_at"], timezone.utc).replace(tzinfo=None)
    run.completed_at = datetime.fromtimestamp(observation["completed_at"], timezone.utc).replace(tzinfo=None)
    run.actual_rto_seconds = rto_seconds
    run.actual_rpo_minutes = rpo_minutes
    run.within_sla = within
    run.summary = {"challenge": challenge, "receipt": receipt, "attestation_state": "verified"}
    await db.commit()
    return {"run_id": run.id, "state": "verified", "actual_rto_seconds": rto_seconds,
            "drill_reference_rpo_minutes": rpo_minutes, "within_sla": within}


@router.get("/runs", response_model=list[RestoreDrillRunOut])
async def list_restore_drills(
    config_id: Optional[int] = Query(None),
    limit: int = Query(200, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.admin, UserRole.operator, UserRole.auditor)),
):
    stmt = select(RestoreDrillRun).where(_run_scope(current_user)).order_by(desc(RestoreDrillRun.created_at)).limit(limit)
    if config_id:
        stmt = stmt.where(RestoreDrillRun.config_id == config_id)
    rows = (await db.execute(stmt)).scalars().all()
    return [_run_out(row) for row in rows]


@router.get("/insights")
async def restore_drill_insights(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.admin, UserRole.operator, UserRole.auditor)),
):
    runs = (await db.execute(select(RestoreDrillRun).where(_run_scope(current_user)))).scalars().all()
    total = len(runs)
    verified = [r for r in runs if verified_run(r)]
    successful = len(verified)
    unverified = sum(1 for r in runs if r.status == JobStatus.success) - successful
    failed = sum(1 for r in runs if r.status == JobStatus.failed)
    pending = sum(1 for r in runs if r.status in {JobStatus.pending, JobStatus.running})
    sla_ok = sum(1 for r in verified if r.within_sla is True)
    sla_breach = sum(1 for r in verified if r.within_sla is False)
    avg_rto = (
        (sum(float(r.actual_rto_seconds or 0.0) for r in verified if r.actual_rto_seconds is not None) /
         max(sum(1 for r in verified if r.actual_rto_seconds is not None), 1))
        if verified else 0.0
    )
    avg_rpo = (
        (sum(float(r.actual_rpo_minutes or 0.0) for r in verified if r.actual_rpo_minutes is not None) /
         max(sum(1 for r in verified if r.actual_rpo_minutes is not None), 1))
        if verified else 0.0
    )
    latest = (
        await db.execute(
            select(RestoreDrillRun).where(_run_scope(current_user)).order_by(desc(RestoreDrillRun.created_at)).limit(20)
        )
    ).scalars().all()
    return {
        "total_runs": total,
        "successful_runs": successful,
        "unverified_legacy_successes": unverified,
        "failed_runs": failed,
        "in_progress_runs": pending,
        "sla_ok": sla_ok,
        "sla_breach": sla_breach,
        "avg_rto_seconds": round(avg_rto, 2),
        "avg_rpo_minutes": round(avg_rpo, 2),
        "latest_runs": [_run_out(r).model_dump() for r in latest],
    }


@router.get("/configs")
async def list_backup_configs_for_drills(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role(UserRole.admin, UserRole.operator, UserRole.auditor)),
):
    rows = (
        await db.execute(
            select(
                BackupConfig.id,
                BackupConfig.name,
                BackupConfig.host_id,
                Host.hostname,
                Host.ip,
                BackupConfig.backup_type,
                BackupConfig.last_run_at,
            )
            .join(Host, Host.id == BackupConfig.host_id)
            .where(_host_scope(current_user))
            .order_by(BackupConfig.name.asc())
        )
    ).all()
    return [
        {
            "id": row.id,
            "name": row.name,
            "host_id": row.host_id,
            "hostname": row.hostname,
            "ip": row.ip,
            "backup_type": row.backup_type.value if hasattr(row.backup_type, "value") else str(row.backup_type),
            "last_run_at": row.last_run_at.isoformat() if row.last_run_at else None,
        }
        for row in rows
    ]
