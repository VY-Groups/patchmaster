# Rollout execution authorization

Before each real ring, the approval checkpoint records the exact proposed host
IDs, network addresses, enrollment IDs, tenant assignments, OS and management
modes along with the operation, package/hold lists, run ID, policy and ring.
The independent approver approves that digest. Changed host selection or
operation parameters hold the rollout; do not silently substitute hosts.
Operators are restricted to unassigned hosts until user tenant memberships
exist. Before job creation, revalidate the enabled policy, approved identity,
host health, maintenance window, active license, and overlapping patch jobs.
Lock host rows in stable ID order to serialize cooperating job creators.
Uncommitted partial batches are rolled back on exceptions.

This is a controller-side authorization boundary, not an agent-side lease.
Existing dispatch pathways that do not share the host lock still need
consolidation. Remote fencing, signed restore receipts, verified full-system
rollback, tenant-scoped read APIs and live fleet acceptance remain open.
