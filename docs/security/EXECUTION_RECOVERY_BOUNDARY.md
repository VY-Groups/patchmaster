# Execution and recovery safety boundary

The consolidated acceptance candidate refuses the legacy job rollback API
until a durable, trusted pre-patch snapshot receipt and independent recovery
authorization are available. A numeric job ID is not a snapshot reference.
Existing source-job status is never changed by this refusal.

Package snapshot rollback on the agent now requires a fresh inventory
matching the captured package/version multiset before claiming success.
Empty, incomplete, mismatched inventories and unsuccessful Windows package
actions are not verified. Full-system restore is still an initiation result,
not evidence of post-reboot integrity.

Job API queries restrict non-admin users to unassigned hosts because user
tenant memberships do not yet exist. Platform administrators retain global
access. This is a conservative interim boundary, not full tenant isolation
across all APIs. Status reads are read-only and active job deletion is refused.
The creation path requires an active valid license.

Remaining: explicit snapshot receipts, trusted per-host TLS for mutations,
independent recovery approval, remote fencing and idempotency, isolated
recovery drills, signed post-reboot evidence, and real fleet acceptance.
