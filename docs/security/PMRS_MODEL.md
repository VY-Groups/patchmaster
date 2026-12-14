# PMRS 1.1 risk ranking

PMRS is a deterministic heuristic, not a calibrated breach probability.
Validate bounded finite numerical factors and literal booleans; reject
unknown fields and all-zero weights. Partial weight overrides are normalized
to sum to one. Missing factor defaults are reported explicitly. Known
exploited vulnerabilities are classified as critical independently of score.
Priority cutoffs are initial engineering defaults (85/65/35), not empirically
validated thresholds. Backtesting excludes the outcome label from model input,
uses tie-aware pairwise accuracy, and refuses to certify a single-class
dataset. Real dated KEV/EPSS/CVE ingestion, vendor backport matching, tenant
scope, remediation orchestration, temporal holdout calibration and UI
integration remain required.
