# Signed rollout authorization

Real rollout dispatch requires a controller-signed Ed25519 approval receipt
binding the exact operation scope digest, run, ring and independent approver
ID. The browser exposes the proposed targets and sends the displayed digest.
The receipt expires after one hour; rotating the dedicated signing key
invalidates outstanding receipts. Requester and approver identities and roles
are revalidated before job admission. Approval and ledger writes remain in
one database transaction. Missing or invalid key configuration refuses
approval. Configure PM_EVIDENCE_SIGNING_KEY using a dedicated protected
base64-encoded 32-byte Ed25519 seed, never the JWT or license key; provision
the same approved key on all controller replicas. Both Compose manifests pass
the deployment setting; the example contains no key. A secure file/HSM
integration, key history, agent-enforced execution fencing and real remote
acceptance are still required. This receipt is not an agent-side lease or
a signed restore-point receipt.
