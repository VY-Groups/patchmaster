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

Tracked deployment configuration, SQL backup and diagnostic export paths
were identified by repository tree metadata only. Their contents were not
inspected or copied. Treat these as potential exposure until the owner
reviews them. Preserve necessary backups in approved private storage,
remove tracked copies through a reviewed change, and rotate any exposed
credentials. Removing a file from the current tree does not remove it
from Git history. No history rewrite or credential rotation is performed
by this change. Gitignore rules prevent accidental additions of new copies
but do not untrack existing files.

## Alert closure criteria

For each open alert, record the alert ID, affected manifest or source path,
advisory/rule, corrected version or code, exact tested commit, and the
post-merge rescan result. Include secret scanning, dependency scanning,
and code scanning separately. No alert is deemed fixed without evidence.
