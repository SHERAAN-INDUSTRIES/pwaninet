# Migration Roadmap

Audit date: 21 November 2026 (Africa/Nairobi). Snapshot: current working tree, including pre-existing uncommitted changes. Audit only; recommendations describe future work.

## Refined sequencing

The proposed package names are useful, but the order is not a strict chain. WP1 and WP2 can run in parallel after acceptance; WP3 needs fresh screenshots before declaring parity. Auth security, offline ownership, API idempotency and platform abstractions start during WP1/WP2 rather than waiting for WP12. WP5 static/public pages can precede complete authentication. WP6 precedes large feature ports. WP8 document/viewer work is a prerequisite for full Spark context parity. Messaging includes calls/notifications rather than leaving global realtime outside the roadmap. Custom admin and security settings must be explicitly accounted for. WP14 must validate the desktop framework before committing to Tauri.

Complexity labels are relative planning judgments, not time estimates: S small, M medium, L large, XL cross-domain/high-risk. Source evidence underpinning each package is in the architecture, API, JS, security, Spark and offline reports; no implementation is included here.

## WP0 — Architecture audit

Dependencies: Current work; engineering acceptance. Complexity: **M**.

Blockers/risks: Static completeness is strong; runtime visual/performance/auth parity remains unverified.

Acceptance: Twelve reports, exact defined inventories, evidence and limitations accepted; no implementation authorization implied.

## WP1 — Separate React repository foundation

Dependencies: WP0 acceptance; choose route ownership/auth direction. Complexity: **M**.

Blockers/risks: Do not accidentally upgrade backend dependencies or initialize in this repository.

Acceptance: Pinned compatible tooling, TypeScript strictness, lint/build/unit/browser smoke pipeline, synthetic fixtures, platform/API interfaces; no production takeover.

## WP2 — Backend API infrastructure

Dependencies: WP0; parallel with WP1 under separate approval. Complexity: **XL**.

Blockers/risks: Incomplete JSON shell/auth/settings, inconsistent exceptions, schema and native lifecycle.

Acceptance: Additive contracts reuse policies/services; schema and cross-account/CSRF/ownership tests; documented JSON/file/SSE errors and native auth; no regression in Django frontend.

## WP3 — Shared design system

Dependencies: WP1; fresh legacy screenshot fixture environment. Complexity: **L**.

Blockers/risks: Inline CSS/cascade, Bootstrap behaviors, dynamic icons and fonts.

Acceptance: Baseline tokens/fonts/CSS parity; buttons/forms/modals/sheets/loaders/light/dark/motion tested at matched viewports.

## WP4 — Authentication pages

Dependencies: WP2 auth/challenge contracts; WP3. Complexity: **XL**.

Blockers/risks: 2FA/recovery/device/account-switch/OAuth continuation and anonymous-login CSRF.

Acceptance: Login, signup, pending 2FA, recovery, verification, linked Google account, logout/revocation and account switch match backend semantics; negative security tests.

## WP5 — Standalone and error pages

Dependencies: WP1/WP3; release/download metadata contract where needed. Complexity: **S-M**.

Blockers/risks: SPA fallback can steal health/files/OAuth/admin routes.

Acceptance: Legal/download/offline/404/error deep links work; correct status and backend exclusions; assets local for offline/native launch.

## WP6 — Persistent application shell

Dependencies: WP2 bootstrap; WP3; WP4 auth boundary. Complexity: **XL**.

Blockers/risks: Multiple history owners, OOB rails, route reload guards, global media/calls.

Acceptance: Nested layouts, responsive rails/bottom nav, scroll/focus/back behavior; one router/connection owner; no duplicate requests/listeners; account-generation invalidation.

## WP7 — Social features and groups

Dependencies: WP2 social/group parity; WP6. Complexity: **XL**.

Blockers/risks: Visibility, sharing, role transfer, media/reels and uploads span services.

Acceptance: Feed/post/comment/reaction/repost/share/profile/group/announcement/member flows and denied cases match; media playback/download behavior preserved.

## WP8 — Academic, documents and library

Dependencies: WP2 policy/dashboard/file contracts; WP6; upload adapter. Complexity: **XL**.

Blockers/risks: Enrollment-derived eligibility, private generated files, timetable processing and PDF workers.

Acceptance: Document/library/search/upload/version/preview/download and timetable/enrollment flow parity; cross-account and changed-entitlement tests; private assets never public-cached.

## WP9 — Messaging, notifications and calls

Dependencies: WP2 membership/socket/native transport; WP6; storage/outbox primitives. Complexity: **XL**.

Blockers/risks: Retired group chat paths, durable messaging, reconnect/media/audio/background lifecycle.

Acceptance: Use active conversations, receipts/reactions/edit/delete/theme/attachments; notification badge and call persistence; replay/dedup/membership revocation; media permission tests.

## WP10 — Spark frontend only

Dependencies: WP2 Spark bootstrap/settings parity; WP6; WP8 viewer/files; realtime/parser tests. Complexity: **XL**.

Blockers/risks: 9k-line controller, durable run recovery, consent/memory/SALS and sensitive output.

Acceptance: All Spark compatibility cases pass against unchanged orchestration/memory/SALS services; context-generation conflicts, interactions, replay, no-store and rendering preserved.

## WP11 — Settings and remaining custom admin pages

Dependencies: WP2 settings/staff contracts; WP6; auth/device rules. Complexity: **L-XL**.

Blockers/risks: Privacy/account deletion/2FA are security flows, not cosmetic settings.

Acceptance: Each inventoried settings/admin route has parity or explicit retained-Django ownership; field/capability checks, device invalidation and account deletion verified.

## WP12 — Offline and performance verification

Dependencies: Starts in WP1/WP2; completes after each feature and WP7-WP11. Complexity: **XL**.

Blockers/risks: Sensitive isolation and idempotency cannot be retrofitted safely at the end.

Acceptance: Offline cold start/read/drafts, interrupted sync, conflicts, revocation/account switch, quota/schema/rollback plus approved visual/performance budgets and traces.

## WP13 — Capacitor Android client

Dependencies: Platform adapters prototyped WP1; WP4 native auth; WP12. Complexity: **XL**.

Blockers/risks: Existing native bundle/bridge, plugin version alignment, background/media and signing.

Acceptance: Bundled offline startup; deep links/secure tokens/push/files/camera/audio/back; Android-device performance, isolation and signed update verified.

## WP14 — Desktop platform validation and Tauri candidate

Dependencies: WP1 comparative prototype; WP4 native auth; WP12. Complexity: **XL**.

Blockers/risks: AGENTS requires evidence before framework selection; OS key storage, IPC and signing.

Acceptance: Approve framework from measured prototype; least-privilege bridge, offline files/sync/updates; Linux/Windows/macOS native CI/manual acceptance and signing.

## WP15 — Production migration and cutover

Dependencies: Accepted WP2-WP12 and platform-specific gates for each released client. Complexity: **XL**.

Blockers/risks: Old clients, service worker releases, redirects and rollback-compatible contracts.

Acceptance: Cohort canary and telemetry thresholds, route manifest, tested instant web rollback, native recovery plan, documented retained routes and approved final cutover.

## Mandatory engineering decisions

Accept the current-working-tree baseline or provide a frozen revision; approve same-origin web proxy vs distinct-origin auth; assign owners for each API/security gap; define native token issuance/revocation and safe stream/file transport; approve offline data sensitivity/expiry/conflict policies; provision synthetic fixture infrastructure; capture matched visual/runtime baselines; verify resolver/schema completeness; define support for existing Android versions and explicit desktop prototype criteria.

WP1 can begin after those foundation decisions are accepted, without waiting for every feature API to exist. Feature rollout must wait for the corresponding contract and security gates. No WP1 implementation, repository creation or dependency upgrade is authorized by this audit's verdict.

