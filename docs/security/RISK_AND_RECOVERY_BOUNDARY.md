# Risk and recovery boundary

Risk view reads actual active host/CVE mappings, adds stored NVD, KEV and
recent EPSS signals, exposes data gaps and provides a page-local PMRS ranking.
Existing mappings are not proof of vendor-aware package applicability;
reported fixed versions remain unverified. No patch is automatically approved.
Non-admin CVE mapping reads/writes and restore-drill reads exclude
tenant-assigned hosts until authenticated user memberships are available.
Untrusted X-Tenant-ID headers no longer establish root or tenant context.

Legacy restore drills used arbitrary restore destinations and HTTP response
status as recovery evidence. Their mutation path is refused and legacy
successes are reported separately as unverified. A policy-provided passed
boolean cannot satisfy the restore drill gate. The replacement requires
isolated target provisioning, authenticated backup and recovery receipts,
independent recovery authorization, post-reboot health and integrity proof,
and real Windows/Linux acceptance. No production restore was performed.
