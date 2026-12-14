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
