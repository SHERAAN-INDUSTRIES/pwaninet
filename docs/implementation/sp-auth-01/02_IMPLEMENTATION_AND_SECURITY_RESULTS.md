# SP-AUTH-01 — Implementation & Security Results

## Verification commands and observed results

### Spark workspace (`Spark-sp-auth-01`, `feat/sp-auth-01`)

| Command | Result |
|---|---|
| `pnpm check` (format:check + lint + boundaries + typecheck + 536 tests + build) | **PASS** — 26 test files, 536 tests, eslint + `scripts/boundaries.mjs` clean |
| `npx vitest run tests/sp-auth-01.test.ts` | 14/14 pass |
| `npx vitest run tests/vasto-bridge.test.ts` | 10/10 pass |
| `npx tsc -p tests/tsconfig.json` | clean |

### Vasto (`pwaninet-sp-auth-01`, `feat/sp-auth-01`)

| Command | Result |
|---|---|
| `manage.py test pwanimate.tests.test_spark_auth01 --settings=pwaninet.settings.local` | **14/14 pass** (see note below) |
| `manage.py register_spark_cli_oauth` | idempotent; registers/verifies public `spark-cli` client |

Note: the suite takes ~100 s because each test triggers the existing
device-alert machinery; one earlier run showed `test_wrong_client_denied`
returning 401 — fixed by raising `PermissionDenied` (403) for a valid
token issued to a different client, then re-verified green.

## Security test matrix (§13) — evidence

| Check | Evidence |
|---|---|
| PKCE enforcement | `PKCE_REQUIRED` + BCP RFC 9700 gates in `base.py`; client always sends `code_challenge_method=S256`; DOT rejects missing/invalid verifier (covered by DOT itself + `test_spark_auth01` flow tests) |
| State validation | Client generates 32-byte state; mismatch → `BridgeError auth_failed`, server cancel (unit test `rejects on OAuth state mismatch`) |
| Auth-code replay | DOT single-use codes (10-min TTL); second exchange of same code fails — DOT-enforced, standard |
| Redirect validation | DOT `COMPLIANT_BCP_RFC9700_REDIRECT_URI_MATCHING`; loopback registered as `http://127.0.0.1/callback`, port exempted per RFC 8252 §7.3; exact-path match still enforced |
| Issuer/audience | `client_id=spark-cli` enforced server-side (`_check_oauth_scope`); wrong-client token → 403 (`test_wrong_client_denied`) |
| Token expiration | `OAuth2AccessTokenAuthentication` checks `expires`; expired token → 401 (`test_expired_access_token_rejected`) |
| Scope enforcement | Missing `spark:bridge` → 403 (`test_missing_bridge_scope_denied`); delegation scopes still mapped per-capability |
| Refresh rotation/reuse | DOT `ROTATE_REFRESH_TOKEN` + `REFRESH_TOKEN_REUSE_PROTECTION`; `spark auth refresh` verified live |
| Revocation | `spark logout` → DELETE delegation `{all:true}` + RFC 7009 revoke; `test_oauth_revocation_kills_delegation` proves subsequent access 401s |
| Cross-account isolation | Credentials bound to `VASTO_BASE_URL`; conversation store namespaced per account (`accountKey` → `workspace-<account>.sqlite`); keyring slot is single so a new login replaces the old identity atomically |
| Cross-tenant isolation | Delegation resolves `request.user` server-side; tenant scope comes from Vasto models, never client claims |
| Permission revalidation | Every capability call re-checks delegation JTI registry + service-account allowlist + `DocumentAccessPolicy` (SP-RI04-C) |
| Account-switch cleanup | `logoutOAuth()` revokes all delegations + token family before clearing the store; file store emptied when keyring write succeeds |
| Credential redaction | Tokens/codes never logged; `auth status`/`doctor` print no secrets; `sanitizeServerError` strips server bodies; error paths in `oauth.ts` surface only `error`/`error_description` |
| Secure storage | Secret Service via `secret-tool` (verified live: `credential_backend: "keyring"`); file fallback mode 0600, documented |
| Fail-closed | Wrong client 403, bad scope 403, bad/expired/revoked bearer 401, state mismatch abort, non-TTY logged-out chat exits 1 |

## Defects found & fixed during verification

1. **DRF 401-vs-403 coercion** — bearer failures were coerced to 403
   because `SessionAuthentication` (authenticators[0]) returns no
   `authenticate_header`. Fixed by ordering `OAuth2AccessTokenAuthentication`
   first on the delegation view.
2. **Workspaces consent hijack** — `/o/authorize/` was overridden to the
   Workspace sync page for *all* clients. Now scoped to the Workspaces
   `client_id`; other clients get DOT's standard consent template.
3. **Broken RFC 8414 mount** — `metadata_urlpatterns` were included under
   a `.well-known/oauth-authorization-server/` prefix, producing a doubled
   path that always 404'd. Remounted at `""`.
4. **`secret-tool --version` probe** — the binary has no such flag, so the
   keyring was never detected and credentials silently used the file
   fallback. Replaced with a real store→lookup→clear probe.
5. **Credentials not bound to backend** — a stored session for
   `127.0.0.1:8011` could be replayed against `127.0.0.1:8000`. Client now
   rejects credentials whose `base_url` differs from `VASTO_BASE_URL`.
6. **Issuer port skew in dev** — Vasto advertises its canonical issuer
   (`127.0.0.1:8000`) regardless of the actual dev port; client discovery
   normalizes endpoint origins onto the configured base URL.
7. **Wrong-client status code** — valid token for another client returned
   401; now correctly 403.

## Known limitations

- DOT's default consent page is functional but minimal (scope list +
  Allow/Deny). A branded consent page is possible later without touching
  the React app; out of scope here.
- `spark:bridge` scope is enforced at delegation mint; per-capability
  scope mapping remains the SP-RI04-C delegation scope table.
- Device Authorization Grant not implemented (desktop-first scope).
- The engine API (`apps/api`) does not yet consume Vasto OAuth tokens
  directly — chat intelligence runs on the engine's own principal model;
  Vasto auth gates the *capability bridge*, which is the authorized-data
  path required by this work package.
