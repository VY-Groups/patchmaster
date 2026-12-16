"""Scoped independent execution observations, not simulated promotion."""
import asyncio
import base64
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from api import ring_rollout as rr
from models.db_models import JobStatus, PatchAction, RingRolloutStatus
from rollout_authorization import issue_receipt
import rollout_execution_evidence as ev


def _keys(monkeypatch):
    signer = Ed25519PrivateKey.generate()
    authority = Ed25519PrivateKey.generate()
    monkeypatch.setenv("PM_EVIDENCE_SIGNING_KEY", base64.b64encode(authority.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())).decode())
    monkeypatch.setenv("PM_ROLLOUT_EXECUTION_VERIFIER_PUBLIC_KEY", base64.b64encode(
        signer.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode())
    return signer


def _sign(signer, challenge):
    now = int(time.time())
    body = {"challenge": challenge, "observed_at": now, "expires_at": now + 300,
            "report_sha256": "a" * 64, "checks": {name: True for name in ev.CHECKS}}
    return {"body": body, "signature": base64.b64encode(
        signer.sign(ev.DOMAIN + ev.canonical(body))).decode()}


def _scope(run, job, host):
    scope = rr._approval_scope(run, 0, [host])
    scope_hash = rr._scope_digest(scope)
    approval = issue_receipt(run.id, 0, scope_hash, 2)
    now = int(time.time())
    run.summary = {"approved_scopes": {"0": {"scope": scope, "digest": scope_hash, "receipt": approval}},
                   "inflight_ring": {"index": 0, "job_ids": [job.id], "host_job_ids": {str(host.id): job.id},
                                     "admitted_at": now}}
    job.started_at = job.completed_at = datetime.fromtimestamp(now, timezone.utc).replace(tzinfo=None)


def _fixture(monkeypatch):
    signer = _keys(monkeypatch)
    host = SimpleNamespace(id=7, ip="192.0.2.7", tenant_id=None, agent_id="agent-7",
                           os="Ubuntu", management_mode="agent")
    run = SimpleNamespace(id=8, policy_id=3, action=PatchAction.install, dry_run=False,
                          status=RingRolloutStatus.running, dispatch_state="active",
                          queue_job_id="fixture-claim", request_payload={
                              "policy_digest": "f" * 64, "requester_id": 1,
                              "requester_role": "admin", "packages": ["pkg-a"], "hold_packages": []})
    job = SimpleNamespace(id=11, host_id=7, action=PatchAction.install, status=JobStatus.success,
                          packages=["pkg-a"], hold_packages=[], dry_run=False,
                          result={"installed": 1}, output="ok")
    _scope(run, job, host)
    return run, job, host, signer


def test_scope_and_signed_observation_required(monkeypatch):
    run, job, host, signer = _fixture(monkeypatch)
    challenge = ev.build_challenge(run, job, host)
    receipt = _sign(signer, challenge)
    assert ev.verify_execution_receipt(challenge, receipt)
    assert not ev.verify_execution_receipt(challenge, receipt, now=receipt["body"]["expires_at"])
    assert not ev.verify_execution_receipt({**challenge, "job_id": 99}, receipt)
    job.result = {"installed": 2}
    assert not ev.verify_execution_receipt(ev.build_challenge(run, job, host), receipt)
    job.packages = ["unapproved"]
    with pytest.raises(ValueError):
        ev.build_challenge(run, job, host)
    job.packages = ["pkg-a"]
    host.agent_id = "replaced-agent"
    with pytest.raises(ValueError):
        ev.build_challenge(run, job, host)


def test_controller_cannot_be_independent_verifier(monkeypatch):
    _fixture(monkeypatch)
    from evidence import _signing_key
    public = _signing_key().public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setenv("PM_ROLLOUT_EXECUTION_VERIFIER_PUBLIC_KEY", base64.b64encode(public).decode())
    with pytest.raises(ValueError):
        ev.verifier_key()


def test_every_job_requires_evidence(monkeypatch):
    session = AsyncMock()
    status = AsyncMock(side_effect=[True, False])
    monkeypatch.setattr(rr, "receipt_status", status)
    assert not asyncio.run(rr._await_ring_evidence(session, 8, [11, 12], 10))
    status.side_effect = [True, True]
    assert asyncio.run(rr._await_ring_evidence(session, 8, [11, 12], 10))
