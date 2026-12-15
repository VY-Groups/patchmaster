"""Independent reconciliation is bound to actual boot and exact consumed execution."""
import base64
import json
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import agent.agent as agent
from agent.agent_parts import execution_reconciliation as recon


def test_reconciliation_requires_new_boot_matching_fence_and_independent_signature(monkeypatch, tmp_path):
    monkeypatch.setattr(agent, "STATE_DIR", str(tmp_path))
    monkeypatch.setattr(agent, "JOB_STATUS", {"state": "idle"})
    monkeypatch.setenv("PM_AGENT_EXECUTION_ID", "fixture-agent")
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setenv("PM_AGENT_RECONCILIATION_PUBLIC_KEY", base64.b64encode(public).decode())
    boot = ["boot-one"]
    monkeypatch.setattr(agent, "_kernel_boot_id", lambda: boot[0])
    fence_path = tmp_path / "patch-execution.active"
    agent._claim_patch_execution()
    marker = json.loads(fence_path.read_text())
    execution_id = "a" * 32
    (tmp_path / ("execution-used-" + execution_id)).write_text(json.dumps({
        "execution_id": execution_id, "agent_id": "fixture-agent", "payload_sha256": "b" * 64,
        "fence_id": marker["fence_id"], "boot_id": marker["boot_id"],
    }))
    assert recon.reconcile_after_reboot(execution_id, {})[1] == 409
    boot[0] = "boot-two"
    challenge = recon.reconciliation_challenge(execution_id)
    now = int(time.time())
    body = {"version": 1, "challenge": challenge, "checks": {k: True for k in recon.CHECKS},
            "report_sha256": "c" * 64, "issued_at": now - 1, "expires_at": now + 60}

    def signed(value):
        return {"body": value, "signature": base64.b64encode(key.sign(recon.canonical(value))).decode()}

    assert recon.reconcile_after_reboot(execution_id, signed({
        **body, "challenge": {**challenge, "agent_id": "different"}
    }))[1] == 403
    assert recon.reconcile_after_reboot(execution_id, signed({
        **body, "checks": {**body["checks"], "service_health": False}
    }))[1] == 403
    assert fence_path.exists()
    permit = signed(body)
    result, status = recon.reconcile_after_reboot(execution_id, permit)
    assert status == 200 and result["execution_success_inferred"] is False
    assert not fence_path.exists()
    assert (tmp_path / ("reconciliation-" + marker["fence_id"])).exists()
    assert recon.reconcile_after_reboot(execution_id, permit)[1] == 409
    agent._claim_patch_execution()
    assert recon.reconcile_after_reboot(execution_id, permit)[1] == 409
    assert fence_path.exists()
