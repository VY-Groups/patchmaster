# Patch compatibility boundary

Declared dependencies are traversed transitively and sorted prerequisites
first; missing metadata, cycles, duplicate IDs, malformed relationships and
conflicting replacements refuse planning. The policy API awaits the result
and labels it unverified: no native package manager transaction simulation
or repository signature validation is implied.

Security filtering now uses explicit active host/package CVE mappings with
recorded installed/fixed versions, not description substring matching.
The four fallback classifiers require authenticated HTTPS, refuse redirects,
validate that results are a subset of the request, and reject unverified
compatibility. Consequently the affected security-only fallback paths are
unavailable until native compatibility evidence is implemented. This is
intentional refusal, not a completed cross-platform patch engine. Native
vendor applicability, backport-aware comparisons, repository provenance
and verified transaction plans remain required.
