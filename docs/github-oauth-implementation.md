# GitHub OAuth Implementation Report

## Modified files
- `users/models.py` — added `SocialAccount`, `SocialProvider`, `SocialAccountLinkMethod`.
- `users/migrations/0043_social_account.py` — creates `SocialAccount`.
- `users/migrations/0044_migrate_google_accounts_to_social.py` — copies existing `GoogleAccount` rows into `SocialAccount`.
- `users/services/github_auth_service.py` — GitHub OAuth service, PKCE, token exchange, profile/email retrieval, rate limiting.
- `users/views.py` — `github_connect_view`, `github_callback_view`, `github_link_view`.
- `users/urls.py` — GitHub routes.
- `users/services/auth_challenge.py` — deferred GitHub link support.
- `users/admin.py` — `SocialAccount` admin.
- `pwaninet/settings/base.py`, `.env.example` — GitHub settings.
- `tests/wp2_2/settings.py` — test settings.
- `users/tests_github.py` — automated tests.
- `vasto-frontend-main/ops/hosted-dev/nginx.conf.template` — proxy GitHub endpoints.
- `vasto-frontend-main/src/app/hosted/auth-routes.tsx`, `src/features/auth/integrated.tsx`, `src/features/auth/account-access.tsx` — enable GitHub redirect.

## Migration instructions
1. Run `python manage.py migrate`.
2. Existing `GoogleAccount` rows are copied to `SocialAccount(provider='google')`; Google code remains compatible.
3. Set `GITHUB_CLIENT_ID` and `GITHUB_CLIENT_SECRET` in the environment.
4. Configure the GitHub OAuth app callback to `https://app-dev.pwaninet.app/users/github/callback/`.

## Test results
- `users.tests_github`: 17 tests passed.
- `users.tests_google`: 51 tests passed.
- Frontend: `npx tsc --noEmit` passed; focused auth tests passed.

## Remaining limitations
- No live end-to-end GitHub login has been verified with real GitHub credentials.
- Google code still uses `GoogleAccount`; `SocialAccount` is additive for compatibility.
- Collision handling redirects to login and requires the user to sign in and retry GitHub linking.
- GitHub link endpoint exists but is not wired into React UI yet.
