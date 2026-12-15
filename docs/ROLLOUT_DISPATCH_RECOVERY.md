# Durable rollout dispatch

Launch and approval persist dispatch ID and queue state in the transaction
that stores run and audit records. PostgreSQL SKIP LOCKED row claims prevent
duplicate dispatch. Unclaimed queued work survives restart; legacy rows
remain unqueued.

Claimed operations are never automatically replayed. Inspect dispatch_state,
dispatch_claimed_at, inflight_ring and PatchJob results through the rollout
API. Active records left by a dead process and uncertain records need
operator reconciliation. No remote fencing or rollback is claimed.
The legacy in-memory ops queue remains for other operation types. Durable
rollout records are exposed in the rollout API; operations queue UI
integration and concurrent PostgreSQL restart acceptance are still required.
