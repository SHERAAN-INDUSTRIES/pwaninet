# WP3 — Application-Wide Lucide Icon Migration Report

## Scope

Migrated every application surface from Bootstrap Icons (`bi-*` font glyphs) to the
vendored Lucide/VastoIcons system (`<i data-lucide>` → SVG via `VastoIcons.render()`).

## Batches

| Batch | Files | Icon refs | Notes |
|---|---|---|---|
| search | 3 | 33 | WP3.1, browser-verified |
| admin | 14 | 147 | WP3.2, 15/15 browser checks |
| notifications | 9 | 62 | WP3.3, dynamic `lucide_icon` filter added |
| posts | 24 | 240 | WP3.4, like/repost state classes preserved |
| releases | 8 | 41 | WP3.5 |
| messaging | 7 | 167 | WP3.6, chat JS module parse fix |
| users-profile | 18 | 120 | profile page, rails, people lists |
| academic-dashboard | 14 | 75 | student dashboard / academic workspace |
| users-settings | 27 | 233 | settings, onboarding, register, notification prefs |
| groups | 23 | 214 | dashboard, detail, settings, announcements |
| documents | 26 | 157 | library, cards, modals, upload, `doc_file_icon` filter |
| shared-pages | 23 | 135 | auth, error pages, downloads, partials |
| calling | 1 | 16 | call shell + controller.mjs mute/avatar icons |

**Total: 197 files, 1,640 reviewed icon references, 336 registry-validated mappings.**

## Intentional exclusions

- Brand/social glyphs remain Bootstrap Icons (font still loaded): YouTube, TikTok,
  Instagram, Spotify, X/Twitter, GitHub, LinkedIn, WhatsApp, Facebook, Telegram,
  Discord, Threads, plus platform marks Apple/Google/Android/Firefox/Safari/Chrome.
- `messaging.frozen/` left untouched (frozen code).
- Spark/PwaniMate keeps its own `spark-icons.js` adapter (delegates to VastoIcons).

## Infrastructure added/changed

- `tests/lucide/application-mappings.json` — Bootstrap→Lucide map + per-batch file inventory.
- `tests/lucide/application_contract.cjs` — registry validity, no competing `bi-` classes,
  accessibility (`aria-hidden`/`aria-label`), template logic unchanged vs `/tmp/wp3-baseline`.
  Extended to accept dynamic `data-lucide="{{ ... }}"` and `icon='...'` include params.
- `tests/lucide/application_browser.py` — new `wp37` mode: renders all 101 WP3.7 templates
  server-side and browser-verifies 8 representative pages.
- `static/css/vasto-navigation-icons.css` — `fs-1`…`fs-6` utilities mapped to
  `--vasto-icon-size` so migrated markup keeps Bootstrap font sizing on SVGs.
- `notifications/templatetags/notifications_rendering.py` — `lucide_icon` filter.
- `documents/templatetags/academic_workspace_extras.py` — `doc_file_icon` filter
  (extension → Lucide file-type icon).
- `users/settings/components/settings_category_item.html` — now takes `icon` /
  `icon_extra_class` / `icon_filled` params (Lucide names); 16 callers updated.

## Runtime icon handling

- JS toggles converted to `VastoIcons.setIcon()` querying `[data-lucide]`:
  password visibility (register, settings), onboarding tour steps, downloads
  empty-states/category icons, group announcement chevrons, group photo like,
  document upload chevrons/file icons, call mute button, pull-to-refresh,
  native update/download alerts, offline view play/pause.
- Guest auth prompt `icon:` payloads still pass Bootstrap names — resolved through
  the WP2 `guestIconNames` adapter in `base.html`.
- `<style>` blocks in settings/groups/documents templates gained `.vasto-icon`
  selector variants with `--vasto-icon-size` mirroring the old `i` font-size rules.

## Verification (all executed)

- `node tests/lucide/application_contract.cjs` → **PASS all: 1640 refs, 197 files, 336 mappings**
- `node tests/lucide/registry.cjs` → **PASS 124 literal icon names; 2346 registry keys**
- `venv/bin/python manage.py check` → **0 issues**
- `node --check` on all touched JS → clean
- Browser suites (Playwright/Chromium):
  - `application_browser.py search/admin/notifications/posts/releases/messaging/wp37`
  - admin 15/15, notifications 7/7, posts 9/9, messaging 11/11, wp37 10/10 — all PASS, no page errors
- WP3.7 server render: 58 templates compile; 41 partials require live view context
  (skipped by design — covered by contract markup checks)

## Known gaps / manual checks

- 41 context-dependent partials (group detail/settings, document modals, register)
  were verified by contract + spot renders, not full view-context renders.
- Academic dashboard verified via contract batch; a live-browser pass on the real
  student dashboard route is recommended before sign-off.
- `staticfiles/` build output not regenerated (collectstatic is a deploy step).
