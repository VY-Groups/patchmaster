# Independent recovery attestation

This API does not execute restores. Provision an isolated recovery endpoint
separately, enroll it as a distinct host, and explicitly configure its host ID
in PM_RECOVERY_ISOLATED_HOST_IDS. Configure the dedicated independent verifier
Ed25519 public key (base64 raw 32 bytes) and the controller evidence signing
key; keep the verifier private key outside the controller.

1. An administrator POSTs /api/restore-drills/attestation-challenges with
   the completed full_system/vm backup log, isolated target ID and expected
   backup artifact SHA-256. A distinct current administrator approves via
   /attestation-challenges/{id}/approve.
2. An independently controlled recovery system performs and observes the
   isolated restore. It must validate source/target identities, the backup
   artifact, isolation, post-reboot and application health, and data integrity.
   It signs the exact challenge and measured observations described in
   recovery_attestation.py using the domain-separated canonical encoding.
3. Submit the receipt to /attestation-challenges/{id}/receipt before expiry.
   The controller verifies the signature, exact binding, current identities,
   deadlines, required observations and independent approval, then persists
   signed evidence transactionally. Receipt replay cannot complete a
   terminal run again. Drill RPO is measured relative to drill start.
4. The rollout restore-drill gate requires a recent valid receipt for each
   observed host, rejects legacy flags and rejects known SLA breaches.

No external restore executor or verifier deployment is provided here. The
verifier is a trusted source of observations; a signature is not proof that
the verifier's implementation or isolation infrastructure is sound.
Live Windows/Linux recovery, key custody, artifact provenance from backup
creation and end-to-end acceptance remain mandatory.
