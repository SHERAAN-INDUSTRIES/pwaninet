# WP2.1 — Production Origin Policy

## Problem confirmed

Before remediation, `pwaninet/settings/production.py` inherited origin lists
from `base.py` that included `http://localhost:*`, private-IP regexes, and
development tunnel origins, with `CORS_ALLOW_CREDENTIALS = True`. WebSockets
had no origin allowlist at all. The effective production posture was broader
than any deployment actually requires.

## Implemented policy

### `WS_ALLOWED_ORIGINS` (new setting)

- `base.py`: `WS_ALLOWED_ORIGINS` env override; default `None` (derive safely).
- `local.py`: explicit development list — localhost/127.0.0.1 dev ports and
  approved `trycloudflare` tunnel patterns used by local realtime testing.
- `production.py`: **constructed from scratch** — first-party origins only:
  - `https://pwaninet.app`
  - `https://*.pwaninet.app` (Channels wildcard syntax)
  - `https://cdn.pwaninet.app`
  - `capacitor://localhost` (native shell)
  - Deployment-derived `CSRF_TRUSTED_ORIGINS` entries are filtered to remove
    loopback hosts before being admitted.
  - No wildcard credentialed origins, no private-IP regexes, no tunnel origins.

### CORS / CSRF in production

- `CORS_ALLOWED_ORIGINS` rebuilt explicitly; private-IP regexes and dev origins
  removed; `CORS_ALLOW_CREDENTIALS` retained (required for same-origin session
  auth) but now only against the explicit allowlist.
- `CSRF_TRUSTED_ORIGINS` filtered of loopback/dev entries.
- Cookie flags unchanged and correct: `Secure`, `SameSite=Lax`, `HttpOnly`
  session cookie; `SESSION_COOKIE_SECURE`/`CSRF_COOKIE_SECURE` on in production.
- `SECURE_PROXY_SSL_HEADER` / `USE_X_FORWARDED_HOST` retained for the
  reverse-proxy deployment; proxy trust is unchanged.

### Fail-closed behavior

- If `WS_ALLOWED_ORIGINS` resolves empty in production, WebSocket origin checks
  deny every browser origin (native/no-Origin path still reaches consumer auth).
- Environment overrides remain possible but must be explicit — there is no
  silent inheritance of development origins.

## Automated coverage — `tests/wp2_1/test_origin_settings.py`

- Asserts production `WS_ALLOWED_ORIGINS`, `CORS_ALLOWED_ORIGINS`, and
  `CSRF_TRUSTED_ORIGINS` contain no `localhost`, `127.0.0.1`, private-IP
  literals/regexes, or tunnel hostnames.
- Asserts `capacitor://localhost` is treated as a native origin, not a web
  loopback origin.
- Asserts local settings still permit development origins (dev ergonomics
  preserved).
- `manage.py check --settings=pwaninet.settings.local` → 0 issues.

## Files modified

- `pwaninet/settings/base.py` — `WS_ALLOWED_ORIGINS` setting.
- `pwaninet/settings/local.py` — explicit dev WS origin list.
- `pwaninet/settings/production.py` — fail-closed origin lists.
- `tests/wp2_1/test_origin_settings.py`, `tests/wp2_1/origin_probe.py` — new.

## Deployment note for engineering

If the React app is served through the same public origin as Django (the
approved direction), **no CORS/CSRF origin entries are needed for it** — it is
same-origin. The explicit lists exist for the Capacitor shell and any approved
cross-origin asset host. Do not add wildcard or private-IP entries to satisfy a
deployment; fix the origin instead.
