# 02 — Service Authentication Architecture

## Selected mechanism

Two-factor request authentication on every bridge call:

```
Authorization: Token <DRF authtoken>     # proves the Spark *service*
X-Spark-App: spark                        # binds the registered application
X-Spark-Delegation: <signed token>        # proves the delegated *user*
```

1. **Service credential** — a DRF `Token` whose user owns an active
   `ServiceAccount` whose `name` is in `SPARK_BRIDGE_SERVICE_ACCOUNTS`
   (default `spark-cli`). Session-cookie auth is explicitly rejected:
   `request.auth` must be a `Token` instance
   (`pwanimate/api/spark_bridge.py::IsSparkBridgeRequest`).
2. **Application binding** — `X-Spark-App` must equal `spark`; a token
   minted for one app cannot be replayed under another header value.
3. **Delegated user token** — Django `signing.dumps` token (itsdangerous
   HMAC-SHA256 under `SECRET_KEY`), salt `pwanimate.spark-delegation.v1`,
   `max_age` = TTL. Claims: `{v, app, uid, jti, scopes, iat, exp}`.
   Verified per request: signature, version, audience (`app`), expiry,
   required scope, jti registry entry (revocation), `user.is_active`,
   and **live session** — the Django session that minted the token must
   still exist and still belong to the same user
   (`pwanimate/services/spark_delegation.py::verify_delegation_token`).

## Why not the alternatives

| Alternative | Rejected because |
|---|---|
| Forward the user's session cookie to Vasto | Session cookies are ambient browser credentials; forwarding them to a CLI/service widens theft surface and couples Spark to Vasto's cookie policy. |
| DOT `client_credentials` + actor assertion | DOT is configured for authorization_code+PKCE only; adding a grant type is a larger auth-infra change. The delegation token already provides equivalent guarantees (audience, expiry, integrity, revocation) with zero new grant machinery. |
| Static per-user API keys | No expiry, no audience binding, no session coupling; worse on every axis. |
| mTLS / IP allowlist alone | Authenticates the channel, not the user; still needs a delegated identity layer. IP allowlisting remains a deployment option on top. |

## Threat model (development)

| Threat | Control |
|---|---|
| Spark service token theft | Token is env-injected (`VASTO_SERVICE_TOKEN`), never written to the credential file, never logged; allowlist + `is_active` revocation. |
| Token replay | `jti` single-use registry entry with TTL ≤ token exp; session binding kills tokens on logout/session expiry. |
| Audience confusion | `app` claim + `X-Spark-App` header both verified; `wrong_application` fails closed. |
| Scope escalation | Per-capability required scope (`documents:read` / `academic:read`); issuance validates against an allowlist; `insufficient_scope` → 403. |
| User impersonation | `uid` comes only from the signed token; service accounts cannot mint delegations (403); identity fields in payloads are rejected by contract schemas. |
| Model-controlled authz | Authorization is entirely server-side (`DocumentAccessPolicy`); nothing in the request payload can widen scope. |

## Development → production transition

- `SPARK_BRIDGE_ENABLED` defaults to `false`; the delegation endpoint
  returns 404 and bridge endpoints 403 when disabled.
- `SPARK_BRIDGE_SERVICE_ACCOUNTS` is an explicit name allowlist —
  production should use a dedicated service account, rotate its token,
  and consider IP allowlisting (`INTERNAL_API_ALLOWED_IPS` pattern exists).
- Delegation TTL is configurable (`SPARK_BRIDGE_DELEGATION_TTL_SECONDS`,
  capped at 3600 s). Production should shorten TTL and move the jti
  registry to the shared Redis cache (already the `sparkbridge` backend
  when `REDIS_URL` is set; falls back to locmem otherwise).
- No permanent development bypass exists: every code path requires the
  same verified delegation.
