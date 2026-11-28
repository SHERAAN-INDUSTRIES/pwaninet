# WP2.1 — Offline Ownership Remediation Report

## Scope

WP0 finding 4 (Medium): mixed-generation offline storage. The legacy
`static/js/storage/indexeddb.js` used a global `vastoStorage` database with no
owner key; `static/js/pwanimate/offline-library.js` admitted unstamped legacy
records, allowed a missing current owner, returned cached blob URLs before
ownership re-validation, and only rejected cross-owner access when **both**
owners existed.

## Files audited

| File | Generation | Disposition |
|---|---|---|
| `static/js/offline-pages-worker.js` | New (account/generation-scoped) | Already fail-closed — unchanged |
| `static/js/offline-capture.js` | New | Already seeds `user_id` — unchanged |
| `static/js/messaging/offline-cache.js` | New | Already owner-namespaced — unchanged |
| `static/js/pwanimate/offline-library.js` | Mixed/legacy | **Remediated** |
| `static/js/storage/indexeddb.js` | Legacy global DB | **Remediated (latent/dormant path)** |
| `static/service-worker.js` | Release-versioned | Unchanged; excludes backend/API routes |

## Remediation — `offline-library.js`

- `currentOwner()` remains `document.body.dataset.userId`.
- **Fail-closed reads:** `get()`, `getAll()`, `getBlob()`, `getBlobUrl()` now
  require `record.owner_id === currentOwner()`; a missing owner or any
  mismatch returns `null`/rejects.
- **Quarantine, never adopt:** `list()` filters to owned records and deletes
  unstamped or foreign records (`pruneForeignRecords`) so ambiguous legacy data
  can never be attached to a later session on a shared device.
- **Blob URL cache keyed by owner:** cached object URLs store `{url, owner}`;
  a cached URL is only reused for the same owner, and a stale foreign URL is
  revoked. This closes the "URL returned before ownership validation" hole.
- **`saveDocument` refuses without an authenticated owner.**
- **`removeLocal` only deletes records the current account owns** — a foreign
  or ambiguous record is never removed (or adopted) by this session.
- **Lifecycle cleanup hardened:** logout/account-switch detection now covers
  GET links (`<a href>` clicks) in addition to form submits, and the matcher
  accepts end-of-string/query/fragment after the action path.

## Remediation — `storage/indexeddb.js` (dormant but latent)

This manager backs the legacy `vastoStorage` DB. It is not on the live
pwanimate path but is reachable static code, so it was hardened rather than
left as a latent cross-account read:

- `_owner()` reads `document.body.dataset.userId`; `_stamp()` writes
  `owner_id` on every `put`.
- `_owned()`/`_filterOwned()` gate `get`, `getAll`, category/source/type
  lookups, and existence checks — fail closed when owner is unknown.
- Cursor-based `clearCacheByType`/`clearTemporaryDataByType` now delete only
  records owned by the current account.
- `clearAll*` primitives remain full wipes — correct for logout/switch purge.

## Regression coverage — `tests/wp2_1/offline_library.test.mjs`

Node test with a minimal IndexedDB fake (4/4 pass; broader Node run 32/32):

- Unknown/missing owner → all reads fail closed.
- Owner sees only own records; foreign and unstamped records excluded and
  quarantined.
- Blob URL cache does not leak across account switches (fresh URL per owner,
  stale URL revoked).
- `clearAll` removes records and revokes object URLs.
- Interrupted-cleanup path: foreign record survives a session that cannot own
  it; switching back does not resurrect the previous owner's bytes.

## Files modified

- `static/js/pwanimate/offline-library.js`
- `static/js/storage/indexeddb.js`
- `tests/wp2_1/offline_library.test.mjs` (new)

## Remaining limitations / deferred

- **No broad offline rewrite was required** — the newer
  offline-pages/capture/messaging-cache generations were already correct, so no
  WP12 blocker was triggered.
- Legacy unstamped records are quarantined (deleted on next `list()`), not
  migrated — consistent with "do not assign ambiguous records to the current
  account."
- The WP1 React Dexie storage is a separate, already fail-closed
  implementation; no production private data was migrated into it.
- Full multi-tab logout invalidation timing is bounded by the existing
  broadcast mechanism; WP12 owns deeper offline lifecycle work.
