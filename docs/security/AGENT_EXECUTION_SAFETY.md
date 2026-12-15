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


## Controller direct patch grants (v1)

Real /patch/execute requests require an Ed25519 controller grant, binding
the full JSON payload, registered agent identity, administrator identity,
stable execution ID and a validity interval of at most five minutes.
The controller requires a unique registered host, active OS patch license,
per-host token and a configured HTTPS destination with certificate/IP
verification. No alternate-port retry after uncertain admission.

Protected controller configuration: PM_AGENT_EXECUTION_SIGNING_KEY is a
base64 raw Ed25519 seed (separate from evidence/recovery keys).
PM_AGENT_EXECUTION_TLS_MAP is a JSON object keyed by registered agent ID,
with ip, port and absolute ca_file fields for an independently provisioned
TLS listener or secured local TLS termination. Agent configuration:
PM_AGENT_EXECUTION_ID and PM_AGENT_EXECUTION_PUBLIC_KEY (base64 raw key).
Provision state directory permissions and distinct trust keys out of band.
There is no self-signed trust-on-first-use or automatic key distribution.

Clients must provide a stable lowercase 32-hex execution_id per intended
operation and reuse it on retries. Durable consumption happens before the
worker starts. Duplicate IDs are refused, not executed again. Do not
discard consumption markers on ordinary restart. A lost acknowledgement
is uncertain, not permission to generate another ID.

Legacy real server-side patch workflow is refused pending signed artifact
and correlated result integration. Direct administrator authorization is
not independent two-person rollout approval. Other mutation endpoints,
UI migration, key lifecycle, authenticated correlated result retrieval
and real TLS/OS acceptance remain pending.


## Correlated execution evidence

The controller reserves an execution ID in PostgreSQL and commits the
host, tenant, requester and signed payload digest before its first HTTPS
mutation request. A repeated ID is refused even if no response was
received. The administrator reads /api/agent/{host_ip}/patch/executions/{id}
rather than redispatching. The agent result is persisted atomically before
fence release and can be retrieved after process restart. It is available
only via the registered host token; the controller verifies host identity,
payload digest, and the configured TLS destination. A missing observation
remains uncertain. Reboot initiation is not successful post-reboot
verification. These are TLS-authenticated receipts, not independently
signed recovery attestations. No automatic retry or fence clearing occurs.


## Signed offline artifacts

Offline install now requires an explicit nonempty list of names, sizes and
SHA-256 digests signed by an independent artifact authority (configured
PM_AGENT_ARTIFACT_PUBLIC_KEY at controller and agent). The operation is
offline_install in the same versioned execution grant format. Both ends
verify the grant, and the agent stages exact verified bytes under the
protected state directory before requiring a successful package snapshot.
The controller never signs caller uploads. Reuse the durable execution
status endpoint for offline outcomes. Upload and cleanup, snapshot
create/delete, queue changes and package-cache refresh share the crash
fence. Other synchronous mutation APIs and backup worker are not yet
unified. Artifact signing UI, automatic artifact distribution, backup
artifact restore and independent post-reboot attestation remain pending.


The signed execution panel now reserves a browser-local reference before
dispatch and reads correlated outcomes by ID; it does not retry after
lost acknowledgements. The controller's PostgreSQL reservation remains
authoritative. Browser storage is not a distributed operator lock or a
substitute for controller-side reconciliation. The legacy unsigned
download-and-install UI is not enabled for mutation. Offline manifests
are imported from an independent authority, not generated from the
operator's arbitrary file selection.


## Independently attested post-reboot fence reconciliation

New signed executions bind their admission to a unique durable fence ID and
Linux kernel boot ID. After a different actual boot, an authenticated
execution read can expose a reconciliation challenge. A separate independent
verifier key (PM_AGENT_RECONCILIATION_PUBLIC_KEY) must sign that exact challenge,
a report digest and affirmative quiescence, inventory, service, data and
recovery evidence checks. The controller admin forwards the attestation
through /api/agent/{host_ip}/patch/executions/{id}/reconcile over verified
HTTPS. The agent durably consumes the fence-specific attestation before
releasing only the matched fence. It does not change historical execution
success or execute another job. Same-boot recovery, legacy fences, Windows
boot identity, actual verifier provisioning, and real reboot acceptance
remain gated. An interrupted reconciliation requires manual review.


## Signed isolated backup artifact recovery

The old arbitrary-path live backup restore endpoint is no longer admitted.
An administrator must select a successful explicit backup log and submit an
independently signed backup_recovery grant containing config/log IDs, stable
execution ID and the exact file name, size and digest. Controller reservation
and verified HTTPS are required; agent verifies with PM_AGENT_RECOVERY_PUBLIC_KEY.
Provision disjoint protected PM_AGENT_BACKUP_RECOVERY_INBOX and
PM_AGENT_BACKUP_RECOVERY_OUTPUT directories on the endpoint. Recovery copies
only verified bytes into a new execution-specific directory, then verifies
the published file; it never extracts archives or overwrites live paths.
The result explicitly identifies isolated_artifact_copy, not database,
service or full-system recovery. Backup workers share the execution fence.
Automatic artifact transfer, real isolated target provisioning, database/VM
restore and independent health acceptance remain separate gates.


## Bounded signing-key rotation

Each authority role may independently configure its operator-controlled
PM_AGENT_EXECUTION_KEYRING, PM_AGENT_ARTIFACT_KEYRING,
PM_AGENT_RECOVERY_KEYRING or PM_AGENT_RECONCILIATION_KEYRING JSON value.
The schema is a list of one active and optionally one retiring public key,
each with public_key (base64 raw Ed25519), not_before and not_after
(Unix seconds), and state. A retiring key may verify only grants issued
before active.not_before and only until its explicit expiry, no more than
300 seconds after cutover. Remove a compromised key immediately; do not
retain it for overlap. Invalid explicit configuration does not fall back
to the legacy single key. With no keyring configured, the existing
single-key contract is preserved. The direct controller signing seed
must match the active execution key during explicit rotation.

Provision the keyring through protected service configuration on each
affected controller/agent; stage coordinated service restarts during a
maintenance window. This is bounded verification and signer selection,
not automated fleet distribution or a production key rotation.


Run python scripts/check_execution_trust.py <public-manifest.json> before
deployment. The manifest contains agent_id and keyrings, where keyrings
maps all four PM_AGENT_*_KEYRING names to the arrays described above.
The preflight rejects duplicate authority keys across roles and keys
outside their active validity window. Output contains public SHA-256
fingerprints and times only. Compare them with the independently
approved deployment record. This validates staged configuration, not
a running service's identity or installed trust state.


## Independently authorized artifact distribution

The controller administrator can POST the existing independently signed
offline_install manifest to /api/agent/{host_ip}/offline/distribute/{name}.
Only a named, approved file in the controller's local repository is
streamed to the configured HTTPS agent. The endpoint independently
verifies the grant and exact bytes, rechecks authorization at publication,
and atomically publishes without replacing different existing bytes.
Transfer is limited to 512 MiB per artifact and a 6000-character manifest
header; larger artifacts require a separate transfer protocol. Distribution
does not consume the execution grant or start installation. Execution
still verifies staged bytes and durably consumes the grant. Real HTTPS,
Windows filesystem publication and complete fleet distribution acceptance
remain required.


## Windows native boot identity candidate

PM_AGENT_WINDOWS_BOOT_ID_ENABLED=1 opts a test endpoint into the native
Windows boot-environment GUID query. It refuses unknown structure lengths,
zero GUIDs and failed queries, with no time-based fallback. The independent
attestation still binds both boot IDs and the original fence. Native API
availability and actual reboot identity change need dedicated Windows
Server acceptance before enabling in production. The frontend supports
submitting a signed reconciliation attestation and transferring approved
artifacts separately from installation.


## Fixed diagnostics and signed service remediation

Live diagnostic commands now use an exact, cross-checked argv catalog
with no shell, arbitrary arguments or caller-selected working directory.
The controller uses the registered endpoint token and configured HTTPS
trust, and the agent requires its registered token. Legacy arbitrary
DevOps scripts and YAML mutation are refused, including controller
dispatch to older agents. This intentionally restricts legacy policy and
admin-task functionality until migration.

Administrators can POST a typed request with execution_id, unit and
desired_state (active or inactive) to /api/agent/{host_ip}/policy/service.
The controller signs the operation using the execution authority and
reserves the ID before verified TLS dispatch. The Linux agent requires
the unit to appear in the protected PM_AGENT_MANAGED_SERVICE_UNITS JSON
list, independently verifies the grant, and uses the shared crash fence.
A fixed systemctl argv observes state before and after mutation; a
successful subprocess exit alone is not completion. Unverified mutation
retains the fence. This is bounded service-state remediation, not a
complete CIS benchmark, arbitrary policy engine, or Windows remediation.


## Signed host trust enrollment

An independently provisioned enrollment public key
(PM_AGENT_TRUST_ENROLLMENT_PUBLIC_KEY) verifies a versioned public-only
host bundle. The envelope body contains version=1, agent_id, generation,
issued_at, expires_at and all four keyrings. The signing domain is
PatchMaster/agent-trust-enrollment/v1 followed by a NUL byte and canonical
sorted compact UTF-8 JSON. The signature uses Ed25519. The enrollment root
must be separate from every execution/recovery role. Enrollment permits
are valid for at most one day; authority key validity is enforced separately.

On a POSIX endpoint with an existing protected configuration directory,
the authorized deployment identity can run
python scripts/install_execution_trust.py manifest.json --directory /etc/patchmaster/trust --expected-generation 0
with the local PM_AGENT_EXECUTION_ID and enrollment public key configured.
The installer serializes updates, verifies the previous signed generation,
requires exactly the next generation, and atomically publishes the bundle.
Configure PM_AGENT_TRUST_BUNDLE_PATH=/etc/patchmaster/trust/trust-bundle.json
in the agent service (with the pinned identity and enrollment key). An
explicit bundle takes precedence over legacy environment keys, and missing
or invalid bundles fail closed. The service reads and verifies the bundle
for each authorization. The installer never installs private keys or
changes the service, and does not permit an ordinary generation rollback.
Privileged file restoration, enrollment-root rotation, Windows ACL-native
installation and automated remote fleet rollout still require their own
acceptance and controls.


## Transactional PostgreSQL recovery drill candidate

On a dedicated isolated POSIX recovery machine only, an independent
PM_POSTGRES_DRILL_PUBLIC_KEY authorizes a one-time custom-format archive
restore. scripts/run_postgres_recovery_drill.py accepts a signed permit,
archive and private evidence directory. The permit body binds source and
different target agent identities, execution ID, archive digest and size,
pinned locally present postgres image digest, expected table count and
validity window. The signing domain is
PatchMaster/isolated-postgres-drill/v1 followed by NUL and canonical JSON.
The worker rehashes private staged bytes before consuming a durable
admission, then uses a disposable local container with no network, host
mounts or published ports. pg_restore is single-transaction and exit-on-error.
The report records observed table count, not application data correctness
or independent recovery acceptance. The independent verifier must still
test application integrity and issue separate accepted evidence. No
production database connection or destination is accepted. Live container
execution, VM restore, full-system restore and integrated controller
drill dispatch remain pending. Mock VM backup success is now refused.
Automatic pre-backup deletion is removed; retention must be separately
verified before implementation.


Hosted Linux CI now resolves the digest of its already provisioned
disposable PostgreSQL image and requires a real pg_dump -> isolated
pg_restore exercise, plus rejection of a malformed archive. A missing
image fails the mandatory CI configuration instead of skipping the test.
This gate does not test production database restoration or application
health, and remains unverified until its exact-head run completes.


## MySQL/MariaDB isolated logical recovery

scripts/run_mysql_recovery_drill.py requires the separate
PM_MYSQL_DRILL_PUBLIC_KEY and signed permit domain
PatchMaster/isolated-mysql-family-drill/v1 followed by NUL and canonical JSON.
The permit pins mysql@sha256:... or mariadb@sha256:..., artifact bytes,
different source/target identities, execution ID and expected table count.
The worker imports into a disposable socket-only container, with no network,
host mounts, published ports, root OS user or global restore-account
privileges. Batch import disables local infile and does not force through
SQL errors. Durable evidence is published only after the expected table
count matches. Since DDL may commit implicitly, the report explicitly
does not claim transaction-wide rollback or independent acceptance.
CI adds MySQL 8.4 and MariaDB 10.11 live SQL import and failure-after-DDL
checks. Application integrity and real infrastructure acceptance remain
separate gates. The malformed duplicate CI job tail in the previous
commit is corrected without removing any previous gates.


## Verified backup retention and offline KVM disk recovery

Retention is an operator-run reversible quarantine, not deletion or a
scheduled production purge. scripts/quarantine_verified_backup.py requires a
separate PM_BACKUP_RETENTION_PUBLIC_KEY signed permit (domain
PatchMaster/backup-retention/v1 followed by NUL and canonical JSON). Its
candidate and at least two distinct newer surviving file records bind
name, size, digest and completed_at. Survivors also carry an independently
asserted recovery report digest. The authority is responsible for validating
those reports and their dataset binding before signing. Run only on a private,
dedicated, quiesced same-filesystem repository. The worker verifies file bytes,
serializes retention, records admission, durably publishes a quarantine link,
rechecks surviving bytes, then removes only the original link. No permanent
purge, production scheduling, or Windows repository support is provided.

scripts/run_kvm_disk_recovery.py uses a separate PM_KVM_RECOVERY_PUBLIC_KEY
and domain PatchMaster/kvm-offline-disk-recovery/v1 followed by NUL and
canonical JSON. A signed permit binds the raw disk bytes, source and different
target identities, stable execution ID and expiration. The operator stages a
quiesced raw artifact in an isolated recovery host. The worker uses a fresh
directory, real qemu-img convert/check/compare and virtual-size validation.
No backing chain, live VM attachment, guest boot, or production overwrite.
The QEMU CI job exercises actual disk conversion and comparison plus retention
regression checks. Full libvirt VM backup, VM boot and application recovery,
Hyper-V and VMware adapters remain separate requirements.

CI correction: E2E runs on supported Ubuntu 24.04. The backend trust import
is explicit, the obsolete unsigned policy test verifies refusal without
network dispatch, and PostgreSQL staged archive input is unbuffered so a
prefix probe cannot advance the OS-level stdin offset handed to Docker.
The prior PostgreSQL failure did not expose stderr; this suspected defect
requires a fresh live run rather than a claimed resolution.


## Cold libvirt lifecycle

scripts/run_libvirt_lifecycle.py implements operator-run cold capture and
isolated transient boot using local qemu:///session or qemu:///system.
The separate PM_LIBVIRT_LIFECYCLE_PUBLIC_KEY signs host-bound permits in
domain PatchMaster/libvirt-cold-lifecycle/v1 (NUL then canonical JSON).
Capture authorizes source VM UUID, exact inactive XML SHA-256 and disk
size; requires an already powered-off, exclusively quiesced x86_64 BIOS
guest with one standalone raw file disk under the approved disk root,
no snapshots, NVRAM or passthrough. It checks source state/configuration
before and after copying and compares disk contents with qemu-img.
It does not shut down or modify the source. Operators must prevent
concurrent source startup and storage writes throughout capture.

Boot authorizes different source/target identities, exact disk permit
SHA-256 (computed over its canonical signed body), bounded vCPU/memory,
domain type (qemu or kvm) and a fixed-format PM_RECOVERY_... guest serial
marker. The separately signed disk permit validates actual bytes. The
worker generates a fresh guest identity and minimal XML (no original
guest XML imported), creates a paused transient guest, validates devices
before resuming, observes a bounded serial marker, and verifies removal.
Only the matching transient guest may be destroyed. A dedicated offline
recovery host and nonconcurrent operator control are mandatory. Failure
leaves evidence and does not authorize retry with the same execution ID.
The receipt records guest boot observation, not application health or
independent acceptance. Hosted CI uses a disposable BIOS fixture under
local unprivileged libvirt with software emulation; hardware KVM,
multi-disk/UEFI, application health, native Hyper-V and VMware acceptance
remain distinct requirements.


## Hyper-V and VMware portable disk adapters

scripts/run_hypervisor_disk_recovery.py requires an independently signed
PM_PORTABLE_HYPERVISOR_PUBLIC_KEY permit, domain
PatchMaster/portable-hypervisor-disk/v1 followed by NUL and canonical JSON.
It binds source/target identity, execution ID, archive size and SHA-256,
validity window and platform (hyperv or vmware). The isolated worker
generates actual dynamic VHDX or single-file monolithicSparse VMDK from
verified raw bytes, compares complete logical contents, checks standalone
metadata, hashes the reconstructed disk and publishes a durable receipt.
The existing real QEMU acceptance job includes both formats and failure
cases. No native hypervisor import, registration, boot or application
acceptance is claimed. Native Hyper-V and vSphere/ESXi lifecycle adapters
must enforce their own platform-specific isolation and VM identity checks;
VMware format compatibility with the intended target must be demonstrated.
