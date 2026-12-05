# SP-AUTH-01 — Authentication Architecture

Browser-based Vasto authentication for the Spark CLI and TUI, implementing
OAuth 2.0 Authorization Code + PKCE (S256) against the existing
django-oauth-toolkit provider. No second identity system was created; no
Vasto password ever reaches the CLI.

## 1. Component map

```
┌──────────────┐   authorize (browser)    ┌──────────────────────────┐
│  spark login │ ───────────────────────▶ │  Vasto /o/authorize/     │
│  (public     │ ◀── code+state (loopback)│  DOT AuthorizationView   │
│   client)    │                          │  → consent → /o/token/   │
└──────┬───────┘                          └───────────┬──────────────┘
       │                                              │ AccessToken (RS256,
       │ POST /o/token/ (code+verifier)               │  audience spark-cli,
       │ userinfo                                      │  scope spark:bridge)
       ▼                                              ▼
┌──────────────────────────────────────────────────────────────┐
│  VastoBridgeClient (packages/bridge)                          │
│  · stores token set in OS keyring (Secret Service) or 0600    │
│    file fallback                                              │
│  · mints delegation: POST /api/spark/delegation/              │
│    Authorization: Bearer <oauth access token>                 │
└──────┬───────────────────────────────────────────────────────┘
       │ X-Spark-Delegation: <delegation token>
       ▼
┌──────────────────────────────────────────────────────────────┐
│  Vasto /api/spark/*  (service token + delegation authz)       │
│  capabilities, academic reads — unchanged SP-RI04-C surface   │
└──────────────────────────────────────────────────────────────┘
```

## 2. Trust model

- **User authentication** = DOT OAuth2 access token (2 h TTL, RS256,
  `aud=spark-cli`, scope `spark:bridge` required).
- **Capability authorization** = SP-RI04-C delegation token minted by
  Vasto *from* the OAuth token. The delegation carries
  `{user_id, app_id, scopes, jti, expiry}` and is anchored server-side
  to the issuing AccessToken — revoking the OAuth token family kills
  future mints; existing delegations die at their own (≤15 min) TTL or
  on explicit revoke.
- Spark Engine API authentication is unchanged: the CLI is a client of
  the engine; Vasto credentials never become model-visible payloads.
  Provider inference auth is fully independent.

## 3. Vasto-side changes (`pwaninet-sp-auth-01`, branch `feat/sp-auth-01`)

| File | Change |
|---|---|
| `pwaninet/settings/base.py` | `spark:bridge` scope added to `OAUTH2_PROVIDER.SCOPES`; `none` added to token + revocation endpoint auth methods (public client support). Existing RFC 9700 settings untouched: PKCE required, refresh rotation + reuse protection, 10-min codes, 2-h tokens. |
| `users/oauth_bearer.py` (new) | `OAuth2AccessTokenAuthentication` — DRF authenticator resolving `Authorization: Bearer` to a DOT AccessToken (sha256 checksum lookup, `is_active`/expiry/scope checks). |
| `pwanimate/api/spark_bridge.py` | Delegation view authenticators reordered OAuth-first (DRF derives 401-vs-403 from `authenticators[0]` only); `post()` accepts Bearer and enforces `client_id == spark-cli` + `spark:bridge` scope; `delete()` supports `{all: true}` bulk delegation revoke. |
| `pwanimate/services/spark_delegation.py` | Delegation issue/revoke extended with an `oauth_access_token` anchor: stores the issuing token reference, supports revoke-by-family, keeps session path intact. |
| `workspace/views.py` | `VastoWorkspaceAuthorizationView` now serves the Workspace consent page **only** to the registered Workspaces client; all other clients (incl. `spark-cli`) get DOT's standard `oauth2_provider/authorize.html`. React consent flow untouched. |
| `pwaninet/urls.py` | Fixed broken RFC 8414 mount: `metadata_urlpatterns` already carry `.well-known/` prefixes, so they are mounted at `""` instead of a doubled `.well-known/oauth-authorization-server/` prefix that 404'd. |
| `users/management/commands/register_spark_cli_oauth.py` (new) | Idempotent registration of public client `spark-cli` (authorization_code, PKCE, redirect `http://127.0.0.1/callback`; DOT exempts the loopback port per RFC 8252). |
| `pwanimate/tests/test_spark_auth01.py` (new) | 14 tests covering the OAuth→delegation path. |

`local.py` already permits `http` redirect schemes in development
(`ALLOWED_REDIRECT_URI_SCHEMES: ['http','https']`); production stays
`https`-only in `base.py` — correct, since loopback `http` is a
native-app exception, not a web-app relaxation.

## 4. Spark-side changes (`Spark-sp-auth-01`, branch `feat/sp-auth-01`)

| File | Change |
|---|---|
| `packages/bridge/src/oauth.ts` (new) | Discovery (`.well-known/oauth-authorization-server`, `/openid-configuration`, `/o/`-prefixed variants; endpoints normalized to the configured base origin), PKCE S256, 32-byte state, ephemeral loopback callback server (127.0.0.1 only, port 0, single callback, timeout/cancel), `openBrowser` (xdg-open/`open`/`start`), code exchange, refresh, revoke (RFC 7009), userinfo. |
| `packages/bridge/src/keyring.ts` (new) | `KeyringBackend` interface + `SecretServiceKeyring` (`secret-tool`). Availability proven by a real store→lookup→clear probe — `secret-tool` has no `--version` and its exit codes can't distinguish "not found" from "daemon down". |
| `packages/bridge/src/credentials.ts` | Schema extended: `auth_method: "session"|"oauth"` + OAuth token fields; `readSecure/writeSecure/clearSecure` (keyring→file fallback); file fallback stays mode 0600 under `$XDG_CONFIG_HOME/spark/`. |
| `packages/bridge/src/client.ts` | `loginOAuth()` (discovery→authorize→loopback→exchange→userinfo→delegation mint), `ensureAccessToken()` refresh with skew, `whoami()`, `authStatus()`, `refreshAuth()`, `logoutOAuth()` (revoke all delegations + refresh-token family); `mintDelegation()` sends `Authorization: Bearer` for OAuth creds. Credentials are bound to `VASTO_BASE_URL` — a stored session for a different backend is never replayed. |
| `packages/bridge/src/config.ts` | `VASTO_OAUTH_CLIENT_ID` (default `spark-cli`), `VASTO_OAUTH_SCOPES` (default `openid profile spark:bridge`), `SPARK_OAUTH_TIMEOUT_SECONDS` (300), `SPARK_OAUTH_REFRESH_SKEW_SECONDS` (60). |
| `apps/cli/src/index.ts` | New commands: `spark login [--no-browser]`, `spark logout`, `spark whoami`, `spark auth status|refresh`, `spark doctor [--deep]`. Legacy `vasto login` retained for the session path. |
| `experiments/e09-unified-runtime/src/authGate.ts` (new) | TUI gate: `vastoAuthInfo()`, pure `gateDecision()`, arrow-key `promptAuthGate()` (Sign in / Continue offline / Exit, cyan-blue theme tokens), `runVastoSignIn()` status lines, `accountKey()` namespace sanitizer. |
| `experiments/e09-unified-runtime/src/index.ts` | `cmdChat` runs the gate when the bridge is enabled and the session isn't `--offline`; authenticated startup prints account + credential backend; non-TTY logged-out startup fails closed with instructions. |
| `experiments/e09-unified-runtime/src/cli.ts` | `accountKey` option namespaces the SQLite conversation store (`workspace-<account>.sqlite`) — per-account history isolation. |
| `tests/sp-auth-01.test.ts` (new) | 14 tests: PKCE/state, authorize URL, discovery, token endpoint shapes, full mocked loginOAuth flow, state-mismatch rejection, credential round-trip, gate decisions, account keys. |
| `tests/vasto-bridge.test.ts` | Test store pinned to file backend (`null` keyring) so tests never touch the real OS credential store. |

## 5. Lifecycle coverage

| Requirement | Implementation |
|---|---|
| First-time login | `spark login` / TUI "Sign in with Vasto" |
| Browser-session reuse | DOT `REQUEST_APPROVAL_PROMPT=auto` re-uses prior grants (observed live: second authorize auto-302'd) |
| Account selection | Vasto login page's existing account handling; CLI never sees passwords |
| Approval / denial | DOT consent form (Allow/Deny); denial redirects `error=access_denied` → CLI fails closed |
| Cancellation | `server.cancel()` + timeout (default 300 s, configurable) |
| Callback timeout | `startCallbackServer` rejects; CLI reports and returns to menu |
| Browser launch failure | `openBrowser` false → manual URL printed, flow continues |
| Token expiration | `ensureAccessToken()` refreshes within 60 s skew before delegation mint/call |
| Refresh rotation + reuse detection | DOT `ROTATE_REFRESH_TOKEN` + `REFRESH_TOKEN_REUSE_PROTECTION` (server-side, RFC 9700) |
| Session revocation | `spark logout` → DELETE delegation `{all:true}` + RFC 7009 revoke refresh family; server test proves revoked tokens 401 |
| Account switching | `spark logout` + `spark login`; conversation store is per-account namespaced; credentials bound to base URL |
| Device Authorization Grant | Not implemented — desktop-first work package; loopback flow covers the target. Documented as future headless option. |

## 6. Data flow for a capability call (authenticated)

1. `VastoBridgeClient.callCapability()` → `ensureDelegation()`.
2. Delegation fresh → reuse; else `ensureAccessToken()` (refresh if within
   skew) → `POST /api/spark/delegation/` with `Authorization: Bearer`.
3. Vasto `OAuth2AccessTokenAuthentication` resolves the DOT token →
   `_check_oauth_scope` enforces `client_id=spark-cli` +
   `spark:bridge` scope → `issue_delegation_token(user, oauth_access_token=…)`.
4. Capability call carries `X-Spark-Delegation` + service `Token` —
   server re-validates delegation JTI registry, scope map, account state.

## 7. Engine API relationship (§9)

The Spark Engine API (`apps/api`) is unchanged: it authenticates its own
principals/sessions. Vasto identity enters Spark only as (a) the OAuth
token set in the CLI's credential store and (b) delegation-scoped
capability results. No Vasto token is forwarded to inference providers;
`SPARK_FREE_ONLY` policy is untouched. Identity is injected by trusted
runtime infrastructure (`RuntimeChatOptions.accountKey` → conversation
namespace), never chosen by the model.
