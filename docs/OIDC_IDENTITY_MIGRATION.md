# OIDC identity migration

New SSO accounts use an immutable SHA-256 digest of the verified issuer and subject. The verified email must be unique and cannot be used to automatically link an existing local or legacy SSO account. Existing accounts remain unbound after the additive migration; a collision returns HTTP 409 and requires a separately authorized enrollment procedure. Do not populate bindings from email alone. Existing local password login is unchanged. No automatic legacy account enrollment is provided in this change.

Login state binds nonce, provider issuer and an S256 PKCE verifier. The browser state cookie remains mandatory. The state store is process-local; multi-worker/HA OIDC requires a shared state implementation before production acceptance. Live provider compatibility and PostgreSQL upgrade/downgrade acceptance remain required.
