"""Native Windows boot identity requires exact structure, nonzero GUID."""
import os
import uuid

import pytest

import agent.agent as agent
from agent.agent_parts.windows_boot_identity import _decode_boot_id, windows_boot_id


def test_decode_native_guid_rejects_invalid_layout():
    boot = uuid.uuid4()
    raw = boot.bytes_le + bytes(16)
    assert _decode_boot_id(raw, 32) == "windows:" + str(boot)
    assert _decode_boot_id(raw, 24) is None
    assert _decode_boot_id(raw[:16], 32) is None
    assert _decode_boot_id(bytes(32), 32) is None


def test_windows_reconciliation_opt_in(monkeypatch):
    monkeypatch.setattr(agent, "IS_WINDOWS", True)
    monkeypatch.delenv("PM_AGENT_WINDOWS_BOOT_ID_ENABLED", raising=False)
    assert agent._kernel_boot_id() is None


@pytest.mark.skipif(os.name != "nt", reason="native Windows identity required")
def test_native_boot_guid_is_stable_during_same_boot():
    first = windows_boot_id()
    assert first and first.startswith("windows:")
    assert windows_boot_id() == first
