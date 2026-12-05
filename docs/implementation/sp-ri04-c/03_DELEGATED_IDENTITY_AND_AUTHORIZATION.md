# 03 — Delegated Identity and Authorization

## Issuance flow (user-facing)

```
Spark CLI                          Vasto
   │  GET /api/v1/auth/csrf/  ────►  csrftoken cookie + token
   │  POST /api/v1/auth/login/ ───►  session cookie (interactive user)
   │  POST /api/spark/delegation/ ► 201 {delegation_token, jti, exp, scopes}
   │  DELETE /api/spark/delegation/?jti=…  (logout/revoke)
```

`POST /api/spark/delegation/` requires `IsAuthenticated` (session). It
rejects service-account users explicitly — a service can never mint a
delegation for itself. Scopes are validated against
`{documents:read, academic:read}`; unknown scopes → 400. TTL defaults to
900 s, capped at 3600 s.

## Token contents (never leaves the trust boundary)

```
{v:1, app:'spark', uid:<user pk>, jti:<hex>, scopes:[...], iat, exp}
```

Signed with `SECRET_KEY` via itsdangerous (HMAC-SHA256), salt
`pwanimate.spark-delegation.v1`. The Django `session_key` is stored only
in the server-side registry entry — never inside the token.

## Per-request verification order

1. Signature + `max_age` (itsdangerous) → `invalid_token` / `token_expired`
2. `v == 1`, `app == 'spark'` → `invalid_token` / `wrong_application`
3. Claim shape (jti/uid/exp/scopes types) → `invalid_token`
4. `exp` not elapsed → `token_expired`
5. `required_scope ∈ scopes` → `insufficient_scope`
6. jti registry entry exists, uid/exp match → `token_revoked` /
   `invalid_token` (unknown and revoked are indistinguishable by design)
7. `user.is_active` → `account_disabled`
8. Live session still valid for `uid` → `session_ended`

## Authorization enforcement

- Capability endpoints map 1:1 to scopes (`CAPABILITY_SCOPES` in
  `spark_bridge.py`): all document capabilities + `citations.resolve`
  require `documents:read`; academic sections require `academic:read`.
- Once authenticated, `request.spark_user` is the *verified* delegated
  user; all downstream queries (`DocumentAccessPolicy`,
  `StudentAcademicEnrollmentService`, timetable/planner services) run as
  that user — cross-user data is structurally unreachable.
- Spark-side, the client stores the delegation token in
  `~/.config/spark/vasto-bridge.json` (0600) and re-mints via the live
  session when near expiry; on 401/403 it retries once after re-mint,
  then surfaces `auth_failed`.

## Revocation paths (all verified by tests)

| Action | Effect |
|---|---|
| `DELETE /api/spark/delegation/` (owner session) | jti registry entry deleted → next call 401 |
| User logout (`/accounts/logout/`) | session record destroyed → `session_ended` 401 |
| Session expiry | same as logout |
| `ServiceAccount.is_active = false` | 403 on all bridge calls |
| Service account removed from allowlist | 403 |
| `SPARK_BRIDGE_ENABLED=false` | delegation 404, bridge 403 |
| User deactivated | `account_disabled` 401 |

## Least privilege

- Service account has no interactive capabilities of its own; it can
  only carry delegations.
- Delegation scopes are a strict subset of what the interactive user can
  do; there is no scope that exceeds user permissions.
- Credential file holds session cookie + delegation token + CSRF token;
  the **service token never touches disk** (env only).
