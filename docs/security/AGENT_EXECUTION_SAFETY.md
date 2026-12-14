# Agent execution safety

Patch dry runs now return a read-only plan, not a simulated installation.
Invalid or duplicate package selections are rejected rather than silently
becoming a fleet-wide upgrade. Arbitrary scripts/flags and unverified
package holds are refused at the patch endpoint. Required package snapshots
must report a nonempty captured inventory before mutation. The agent verifies
requested packages are present after execution.

The worker admission lock and exclusive local patch-execution.active marker
prevent simultaneous patch workers and automatic replay after process
interruption. The marker is removed only after persisted successful or
explicitly non-mutating results. A failed/interrupted mutation requires
operator reconciliation; do not delete the marker until the endpoint and
job outcome have been independently verified. This is not distributed
agent-side signed lease fencing: other mutation endpoints still need a
unified authorization path, and local state durability needs acceptance
on Windows and Linux.


## Shared worker fence and signed recovery admission

All asynchronous workers now share the legacy crash-fence pathname. A failed
worker or scheduled reboot/shutdown retains the fence; resetting the status
does not clear it. POSIX directory entries are synced. Operators must reconcile
interrupted effects before clearing a fence; this is not automatic reboot
recovery. Other synchronous mutation routes are not yet covered.

Direct package recovery requires a short-lived Ed25519 authorization from an
independent authority. Provision a unique PM_AGENT_EXECUTION_ID and a base64
raw 32-byte PM_AGENT_RECOVERY_PUBLIC_KEY through protected agent configuration.
The signed body binds the operation, identity, explicit snapshot name, SHA-256
of packages.json, a random 32-hex nonce, issuance and expiry (maximum 300 seconds).
See recovery_authorization.canonical for the domain-separated encoding.
Nonce consumption precedes mutation and survives restart. A failed or
unverified result retains the shared fence. No controller issuer, key rotation,
trusted deployment provisioning or signed recovery-report exchange is included
yet. Upload/URL restore is refused until a signed artifact workflow exists.
Full-system restore initiation is not verified recovery. Legacy backup and
other synchronous mutation paths remain separate outstanding acceptance gates.
