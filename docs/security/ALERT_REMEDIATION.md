# Security remediation and verification

The GitHub security dashboard count is not a verified list of findings until
the individual alert records are available. Do not dismiss findings based
on a successful unrelated build.

This candidate incorporates the ten frontend dependency updates from #12
and the existing backend Authlib 1.9.1 correction. Extended CI audits the
backend, agent and vendor Python manifests independently, plus production
and development npm dependencies. Audit outages and vulnerability findings
remain blocking. Current CI, CodeQL and the repository security dashboard
must be reviewed before declaring closure.

## Sensitive deployment material

The tracked production environment file, SQL backup and diagnostic CSV
are removed from this candidate's current tree. The production environment
is replaced by a credential-free example; packaging and installation now
use that example. Existing local deployment files must remain private.
The owner reports that credentials are expired; independent revocation
and exposure verification are still necessary. Historical commits retain
the removed files. Preserve any required backup in approved private storage.
No history rewrite, credential rotation or deletion of a live database
has been performed. Gitleaks findings still require an exact-head rescan.

## Alert closure criteria

For each open alert, record the alert ID, affected manifest or source path,
advisory/rule, corrected version or code, exact tested commit, and the
post-merge rescan result. Include secret scanning, dependency scanning,
and code scanning separately. No alert is deemed fixed without evidence.
