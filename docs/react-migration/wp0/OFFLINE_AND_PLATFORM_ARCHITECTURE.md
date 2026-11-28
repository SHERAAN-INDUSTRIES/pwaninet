# Offline And Platform Architecture

Audit date: 21 November 2026 (Africa/Nairobi). Snapshot: current working tree, including pre-existing uncommitted changes. Audit only; recommendations describe future work.

## Existing implementation

Offline work is already substantial. `static/service-worker.js:1` versions caches by release/build/revision and serves core assets. Its fetch handler at line 286 routes navigation through OfflinePages, clears on account-changing paths, bypasses ordinary HTMX fragments and handles virtual media range requests. `static/js/offline-pages-worker.js:1` implements account-scoped rendered pages, denied routes/actions, authorization response headers, generation checks, invalidation and deletion of owner media/chat databases. `static/js/offline-capture.js:4` seeds capture with the body's user ID. `pwaninet/offline.py:1`, `pwaninet/native_offline.py:1` and `pwaninet/middleware/cache_headers.py:1` are part of the backend approval boundary, not replaceable generic browser caches.

At the same time, `static/js/storage/indexeddb.js:8` has a global vastoStorage database and URL/ID keyed stores; upload and messaging have additional managers. Spark offline-library additionally allows unowned legacy records or missing current owner (`static/js/pwanimate/offline-library.js:98`, `:130`, `:148`), while newer messaging caches are owner-namespaced (`static/js/messaging/offline-cache.js:25`). Spark has logout/switch cleanup hooks at line 445, but absence of an owner must fail closed even when hooks are missed. This is a mixed-generation storage architecture. Do not assume a new Dexie wrapper automatically fixes existing account isolation or safely migrates old data. Enumerate old databases/caches, prove owner metadata, migrate only demonstrably owned records, and discard or quarantine ambiguous records rather than attaching them to the current user.

`capacitor.config.json:4` already bundles `www`, allows specified remote navigation and disables Android service-worker request resolution. `www/launch.js:1`, `static/js/native-offline.js:1` and the Android bridge are relevant existing adapters. A new React build must start from its local bundle without remote Django HTML, retain deep links and auth callback behavior, and not silently depend on the current remote navigation shell. No Tauri implementation was established in the inspected source; desktop readiness requires a prototype and target-platform verification under `AGENTS.md`.

## Capability decisions

- Launch: local HTML/JS/CSS/fonts/icons and a minimal last-account selector can render offline. Initial sign-in and revocation validation need connectivity. Do not auto-unlock another account from a stale last-user flag.
- Navigation: React Router can move between bundled routes offline. Pages without approved account data show an explicit unavailable/download-required state; no network fallback to arbitrary cached authenticated HTML.
- Documents: explicit authorized download stores metadata and file bytes with account ownership, version/hash, MIME and access expiry policy. Reading/downloading to the viewer works offline after download; new entitlement checks, search outside cached metadata, sharing and uploads remain online.
- Message history: previously synchronized authorized conversations can render offline, including cached attachments. Live delivery, typing, receipts and calls require connectivity. Queued outgoing messages remain visibly pending and do not claim a server ID/read state.
- Posts/reels: cached metadata and user-approved media can be browsed offline. Recommendations, fresh feed, reactions/shares and moderation need connectivity; media seeking needs range-capable file/blob adapters. Avoid blanket caching of every feed video.
- Spark history: locally approved conversation snapshots can render with bundled Markdown/LaTeX assets. Cloud inference, run continuation, authoritative memory changes, SALS writes and live agent status remain online. Offline display must not imply a run stopped or a consent action succeeded.
- Preferences: local non-sensitive display preferences work offline, synchronized later if server-backed. Security/privacy/consent/account changes should not be silently queued as ordinary appearance settings.
- Composition: durable account-scoped draft text and attachment references can be saved locally. Sending requires online authentication and current conversation permission. Explain unsent, retrying, failed and accepted states distinctly.

## Proposed storage boundary

Use a StoragePort with accountId and schemaVersion required by every call. Web adapter: Dexie/IndexedDB for structured records, Cache Storage only for public immutable assets and explicitly approved file objects where suitable. Native adapters: SQLite or audited equivalent for structured data and managed file storage for downloads, with credential/encryption keys in platform key storage. Domain records and outbox semantics remain shared; web storage APIs are not a substitute for native filesystem/keychain guarantees.

Partition queries, databases/file directories and encryption keys by stable backend account ID plus environment/tenant where applicable. Each record needs server ID, version/update timestamp, deletion marker, owner, sync state and last authorized/validated time. Never use only a URL, current username or global localStorage key as an authorization namespace. Do not persist memory/health/academic-private records by default merely because TanStack Query supports persistence.

## Service worker policy

Precache hashed public app assets at install. Make asset cache-first immutable; stage a new build and activate with a controlled reload that preserves drafts. Keep API auth/login/private memory/stream responses network-only by default. Offline reads come from approved structured stores, not generic fetch caching. Respect no-store, signed URL expiry and server eligibility; never cache CSRF tokens or credentials as page content. Preserve Range/206 behavior for saved media. Keep SPA fallback restricted to owned frontend routes, excluding `/api`, `/accounts`, `/o`, file endpoints, admin, webhooks and backend health/schema.

Separate immutable app-version cache invalidation from account data. On login/switch, cancel old queries and streams first, advance an identity generation, close old database handles, purge/lock old account stores, then bootstrap the new account. Late responses with old generations cannot write. On logout/revocation, invalidate in all tabs/windows via broadcast and remove sensitive rendered state, temporary files and object URLs. Prove actual deletion or encryption lock despite blocked IndexedDB handles. Offline access revocation cannot be instant while disconnected; define maximum offline authorization age and communicate that limitation.

## Sync and conflict policy

An outbox item has a client UUID/idempotency key, owner, operation type, payload, dependency IDs, base version, attachment state, created time and retry status. Serialize dependent operations, retry transient failures with backoff/jitter, and stop on authorization errors. Backend idempotency is a prerequisite: a durable client queue alone does not prevent duplicate messages or uploads.

Messages append once with server reconciliation; edits use base versions and show conflicts. Reactions/bookmarks should express desired state rather than blind toggles on retry. Preferences can use per-field last-write rules for non-sensitive values. Academic records, consent and memory conflict handling remain backend-authoritative and online-first. Persist tombstones and sync cursors, recheck membership before replay, and never replay user A's queue as user B. Quota/permission failure leaves an explicit failed item, not an endless retry.

## Platform gates

Capacitor: verify Android back, app links, camera/file permissions, MIME/URI conversion, uploads after backgrounding, push token registration/revocation, native audio, OS storage eviction, offline cold start and signed update installation. Existing package declarations mix Capacitor CLI 7 and runtime/plugin 8 ranges (`package.json:1`); audit compatibility in WP1/WP13 without upgrading dependencies in WP0.

Tauri: follow repository instructions to prototype Tauri 2 and/or Electron before final framework selection; measure font rendering, memory, cold startup, accessibility and Linux compatibility. Tauri remains the proposed candidate, conditional on evidence. Restrict capabilities/IPC/file and URL scopes, disallow untrusted remote content from native APIs, use system-browser auth, signed updates and schema migrations. Build/sign/test Windows and macOS on appropriate hosts; Linux-only evidence cannot certify them. See [Tauri capabilities](https://v2.tauri.app/security/capabilities/) and [Tauri security](https://v2.tauri.app/security/).

## Acceptance

Test offline cold launch, every saved content family, expired eligibility, missing files, disk quota, interrupted writes, duplicate reconnect, logout/account switch while requests are in flight, multi-tab invalidation, revoked conversation membership, cache schema upgrade/rollback and app update. Security controls must be proven before enabling sensitive persistence, not deferred to final performance testing.

