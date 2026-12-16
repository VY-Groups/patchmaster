# Independent rollout execution evidence

Real rollouts require per-ring signed approval of exact policy, requester,
action, requested/held packages, dry-run flag and host/agent/tenant identity.
The administrator confirms the displayed digest; controller Ed25519 receipts
expire after one hour. Dispatch uses persisted claims, locked policy and
host rows, and rechecks scope, health, maintenance and expiry before job
admission. Missing independent verifier configuration or agent identity
blocks real admission. Legacy claims are never automatically replayed.

A successful job row alone cannot promote a ring. An administrator retrieves
the completed job challenge using GET
/api/ring-rollout/runs/{run_id}/jobs/{job_id}/execution-evidence.
An external independent verifier must observe the actual remote action,
exact operation, result and post-patch health, retain its report, and sign
the body over compact sorted ASCII JSON (no NaN) prefixed by
PatchMaster/rollout-execution-evidence/v1 and NUL. The body contains the exact
challenge, observed_at and expires_at (epoch seconds, maximum one hour),
report_sha256, and the four true checks execution_observed,
operation_matches, result_verified, post_patch_health. POST {body, signature}
with a base64 Ed25519 signature to the same endpoint. Configure
PM_ROLLOUT_EXECUTION_VERIFIER_PUBLIC_KEY distinct from the controller key.

The challenge binds run/ring/claim, approval digest, job, complete host
identity, operation, admission/start/completion times and hash of result
and output. Each job has one transactional receipt; duplicates are refused.
The worker checks every receipt against fresh DB state before post-gates
and promotion. Missing, expired, changed or invalid evidence holds the ring.
This is not a native transport attestation protocol or an external verifier
service. Verifier provisioning, real remote observation, report custody
and end-to-end production acceptance remain required.

Unmerged migration order: 0014 -> 0017 (air-gap) -> 0016 (dispatch) ->
20261216_0019 (execution evidence). Reconcile downstream relay and direct
execution revisions before release; never deploy competing migration histories.
