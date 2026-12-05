# SP-AUTH-01 — Real Vasto Integration Results

Live end-to-end verification against the real Vasto backend (Django +
django-oauth-toolkit), not mocks. Dev stack: worktree
`/home/zayne/projects/pwaninet-sp-auth-01` on `127.0.0.1:8011`,
database `pwaninet_spri04c`, seeded student `sp_ri04c_student`.

> **Account caveat (founder acceptance):** the browser leg was driven
> with curl using a real Vasto web session for the seeded dev student —
> the identical HTTP flow a browser performs (GET authorize → consent →
> POST allow → redirect to loopback). The CLI's own loopback listener,
> PKCE verifier, state check, token exchange, userinfo and delegation
> mint all ran unmodified. A founder run with a real account in a real
> browser is the remaining manual step (see 04 runbook).

## Observed live results

### OAuth authorization (server side)

- `GET /o/authorize/?response_type=code&client_id=spark-cli&…&code_challenge_method=S256`
  → 200 DOT consent page (`oauth2_provider/authorize.html`) listing
  `openid profile spark:bridge`.
- Consent POST → `302 http://127.0.0.1:<port>/callback?code=…&state=…&iss=…`
  — loopback redirect accepted despite the ephemeral port (RFC 8252).
- Repeat authorize with an existing grant → `302` auto-approval
  (`REQUEST_APPROVAL_PROMPT=auto`), i.e. browser-session reuse works.

### Token endpoint

`POST /o/token/` (public client, no secret) returned:

```json
{ "access_token": "…", "expires_in": 7200, "token_type": "Bearer",
  "scope": "openid profile spark:bridge",
  "refresh_token": "…", "id_token": "<RS256 JWT, aud=spark-cli>" }
```

### Delegation mint via OAuth Bearer

`POST /api/spark/delegation/` with `Authorization: Bearer <access_token>`
→ `201` `{app_id: "spark", delegation_token, jti, expires_at,
scopes: ["documents:read","academic:read"]}` — no session cookie, no
service token on this leg.

### CLI commands (all live)

| Command | Result |
|---|---|
| `spark login --no-browser` | printed authorize URL → loopback callback → "Signed in to Vasto as sp_ri04c_student (OAuth, browser flow)" |
| `spark auth status` | `{logged_in: true, auth_method: "oauth", username: "sp_ri04c_student", oauth_expires_at: …, credential_backend: "keyring"}` |
| `spark whoami` | `{username: "sp_ri04c_student", auth_method: "oauth"}` (live `/o/userinfo/`) |
| `spark auth refresh` | "OAuth tokens refreshed." (rotation succeeded) |
| `spark vasto academic profile` | real enrollment data (SMA B203, SCS B207) via OAuth-anchored delegation |
| `spark logout` | "Signed out of Vasto; credentials cleared." — subsequent `auth status` → `logged_in: false` |
| `spark doctor` | all checks PASS: bridge flag, base url, service token, vasto reachable (200), oauth discovery (`…/o/authorize/`), stored credentials |

### Credential storage

- `credential_backend: "keyring"` — tokens stored via Secret Service
  (`secret-tool`); `~/.config/spark/vasto-bridge.json` reduced to `{}`.
- File fallback verified earlier (`credential_backend: "file"`, mode
  0600) before the keyring probe fix.

### TUI gate (e09 `spark chat`)

- `spark chat --offline` → proceeds in offline mode, no gate.
- `spark chat` (live, logged out, non-TTY) →
  `[auth] Vasto bridge is enabled but no session exists. Run spark login
  … or spark chat --offline` and exit 1 — fail closed, no silent fallback.
- Interactive TTY path renders the Sign in / Continue offline / Exit menu
  (code path shared with the verified `gateDecision` matrix; the menu
  itself is keyboard-driven and was exercised via unit-level seams —
  live arrow-key walkthrough remains a founder step).

## Acceptance scenarios A–J status

| # | Scenario | Status |
|---|---|---|
| A | Browser login → automatic CLI return | **VERIFIED** (curl-driven browser leg; real-browser founder rerun pending) |
| B | Session persistence across restarts | **VERIFIED** — keyring creds survive process exit; `auth status`/`whoami` work in fresh processes |
| C | "What units am I taking?" | Bridge path verified (`academic profile`/`units` return real enrollments); full chat-turn grounding is engine-side and unchanged |
| D | Real document discovery | `documents.discover` verified in SP-RI04-C on same stack; OAuth delegation path now feeds it |
| E | Grounded teaching | Retrieval path unchanged; requires founder account with real documents (Mode B/C caveat from SP-RI04-C still applies) |
| F | Context continuity | Conversation store per-account namespaced; multi-turn behavior unchanged |
| G | Account isolation | Two-account live test pending founder second account; enforced by per-account conversation namespaces + single keyring slot + server-side user resolution |
| H | Revocation | **VERIFIED** — `test_oauth_revocation_kills_delegation` + live `spark logout` → `logged_in:false` |
| I | Service failure | `spark doctor` reports unreachable backend; non-TTY chat fails closed; degraded/offline mode explicitly labelled |
| J | Logout | **VERIFIED** — live logout + status check above |

## Environment notes

- Dev issuer is `http://127.0.0.1:8000/o` (canonical); the dev server ran
  on 8011 — client discovery normalizes endpoint origins to the
  configured `VASTO_BASE_URL`, verified (`doctor` shows 8011 endpoints).
- `/api/health/` hangs on this dev stack (pre-existing staticfiles quirk);
  `/api/health/ready/` returns 200 and is what `doctor` uses.
