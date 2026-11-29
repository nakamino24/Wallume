# Wallume Product Integrity Audit Report

Branch: `fix/product-integrity`  
Date: 2026-11-28  
Phase status: **code-complete for automated/static verification; runtime E2E/manual matrix pending final sign-off**.  
Scope: static code audit + targeted fixes + automated gates. No production deploy, no merge to `main`, no data migration executed.

## Verification Gates

| Gate | Result |
| --- | --- |
| Backend (`backend/.venv`, `pytest backend/tests -q`) | **324 passed, 75 skipped, 1 warning, 3 subtests passed** |
| Frontend typecheck (`npx tsc --noEmit`) | **clean** |
| Frontend tests (`npx jest --runInBand`) | **39 suites, 342 tests passed** (rerun after final fixes) |

## Audit Method

- Inspected git branch/HEAD/history, working tree, and touched frontend/backend flows.
- Traced high-risk flows through UI → client → API → service/repo behavior where code was changed.
- Prioritized financial/data-integrity defects, silent failures, stale-state lies, and split-editor contract.
- Did **not** claim exhaustive manual/E2E coverage of every screen/device/network condition. Remaining items are listed below.

## Findings & Fixes

### P0/P1 — Money / Data Integrity

| Area | Finding | Fix | Verification |
| --- | --- | --- | --- |
| Account deletion | Deletion could wipe a shared household scope, risking other members’ data. | Scoped deletion to the user’s own owned data; protected shared-household case. | `backend/tests/test_integrity_phase1.py` / Phase 1 suite. |
| Split delete | Deleting one split part could under-reverse wallet effect when group sum/legs were inconsistent. | Delete resolves full split group and reverses the pooled applied amount once; legacy/partial wallet-amount fallback is conservative. | `test_split_transactions.py`, `test_integrity_phase1.py`. |
| Recurring mark-paid | Concurrent mark-paid could double-post. | Added claim/guard (`claim_next_date` path) so only one posting wins; client surfaces 409 as already-posted. | Backend money-atomicity tests including race coverage. |
| Goal contribute | Contribution could race/double-apply. | Made contribute path atomic/guarded; frontend disables double-tap during submit. | Backend tests; `frontend/app/goal/[id].tsx` loading guard. |
| Wallet delete | Wallet removal could tear related state. | Wallet delete runs in transaction and deactivates related recurring items as needed. | Backend money-atomicity tests. |
| Import | Import had TOCTOU/dedupe risk. | Import lock + in-transaction dedupe. | Backend tests. |
| Split patch | Old endpoint rejected add/remove/count change and had ambiguous total-change behavior; UI could expose add/remove without safe end-to-end semantics. | `PATCH /transactions/{id}/splits` now replaces the group atomically, allows add/remove/relabel, **enforces split-total invariant** (`sum == old split total`), and touches wallet only when total would change — which is now rejected by invariant. Rebuild preserves stable ids in order where possible. | `test_split_transactions.py`, updated integrity test for legacy missing `split_total`. |

### P1 — Split Editor Contract (Spec)

| Requirement | Status | Evidence |
| --- | --- | --- |
| Metadata fields not editable unless saved | Fixed | Edit screen saves date/merchant/note through allowed single PATCH before group save. |
| Amount redistribution persisted while maintaining split-total invariant | Fixed | Client blocks unbalanced save; backend rejects sum != split total. |
| Add/Remove Part works end-to-end or unavailable | Fixed (works) | SplitEditor add/remove active; backend accepts count changes; group rebuilt atomically. |
| Split-fetch failure distinguishable from genuinely non-split | Fixed | Edit screen has `unknown/loading/error/split/single` states; 400 => not split; network/other failure => explicit retry/edit-as-single, save disabled while unresolved. |
| Wallet balances affected exactly once by established rules | Fixed by design | Total-invariant patch does not move wallet; create/delete reverse/apply pooled total once. |

### P1/P2 — Auth, Errors, Stale State

| Area | Finding | Fix | Verification |
| --- | --- | --- | --- |
| 401/session expiry | Expired session could leave stale UI behavior. | API client emits session-expired event; `AuthProvider` subscribes and clears session state. | `__tests__/auth-refresh.test.tsx`. |
| Confirm dialogs | Failures could be swallowed. | `confirmAction`/dialogs now await and surface actionable errors. | Code review + affected screens. |
| Silent mutation catches | Multiple screens swallowed delete/update failures (wallet tx, plan items, recurring, debts, goals, investments, onboarding payday, import/report secondary paths). | Added `Alert`/inline error state; preserved input where relevant. | Typecheck/tests; manual code trace. |
| Home bills | Bills fetch failure could render as empty/no-bills. | Keeps stale bills and sets `billsError` stale indicator. | Code trace. |
| Transactions list (unfiltered) | Store error could look like empty state. | Renders store error with retry. | Code trace. |
| Profile updates | Currency/payday/workweek/language/notification updates could fail silently. | Try/catch + alert; notification toggles roll back optimistic state. | Typecheck. |
| Signup errors | Generic signup failure hid actionable reason. | Maps 409/429/5xx/network to specific messages; added `auth.error.emailExists`. | Typecheck. |
| Wallet cache | Wallet create/edit/delete didn’t invalidate wallets cache. | Calls `invalidateWalletsCache()` after successful mutations. | Code trace; existing focus refresh remains. |

### P2 — Validation / UX Truthfulness

| Area | Finding | Fix |
| --- | --- | --- |
| Debt form | Negative remaining/rate/monthly could pass due to truthy parse fallback. | Explicit non-negative validation. |
| Split save | Unbalanced client submit could reach server. | Client blocks <2 parts and sum != split total with clear error. |
| Import success alert | Dismiss label was “Save”, misleading. | Uses `common.ok`. |

## Known Remaining Risks / Not Fully Verified

These are **not** claimed complete by this pass:

- **Exhaustive feature-by-feature E2E/manual audit** across every screen, network failure, and device state for: auth/password recovery, transfers, wallets, budgets, goals, plans, debts, investments, assets, recurring, receipts, AI Coach, localization, and all settings flows.
- **Post-mutation refetch correctness** after navigation/reopen for every screen (many screens use `useFocusEffect` reload; not all were runtime-verified).
- **Plan detail amount edits** now commit on blur (not per keystroke) with sequence-guarded rollback; blur-before-navigate can still lose an uncommitted in-field edit.
- **Debt planner** now loads on focus and explicit apply, not on every extra-payment keystroke.
- **Optimistic rollback completeness** for every mutation path (fixed where found; not exhaustively proven).
- **Duplicate request/idempotency** coverage across all mutation endpoints (key money paths covered; create/edit forms have loading guards; full backend/client matrix not produced).
- **Legacy data compatibility** beyond covered split/wallet-amount cases.
- **Receipts end-to-end**: upload/create failure path now avoids duplicate-create, but no dedicated receipt E2E was added.
- **Transfers** were not given a dedicated new integrity patch in this pass; they rely on existing behavior and earlier tests.
- **Create/edit forms** now surface API error messages where previously generic; wallet create/edit/delete invalidate wallets cache; signup maps duplicate/rate-limit/network/server errors.
- **Password recovery** screens were reviewed statically; no new automated E2E added.
- **Migrations**: none run. Any schema/data migration requires backup, read-only audit, dry run, impact report, rollback strategy, and explicit authorization.

## Files Touched (high level)

- Backend: `backend/app/api/transactions.py`, `backend/app/api/coach.py`, split/integrity tests.
- Frontend: split edit/status/save, auth/session expiry, transaction store wallet invalidation, confirm utility, profile/signup/onboarding/wallet/budget/goal/investment/recurring/plan/debt/home/transactions/reports/import screens, i18n.

## Verification Summary

- **Automated gates (final):** backend `324 passed, 75 skipped, 1 warning, 3 subtests passed`; frontend `tsc --noEmit` clean; frontend Jest `39 suites, 342 tests passed`.
- **Code audit completed:** mutation screens inventoried; create/edit/delete/mark-paid/contribute flows checked for loading guards, error surfacing, cache invalidation, and confirmed navigation; split/transfer/recurring/goal/wallet money paths covered by targeted backend tests.
- **Runtime E2E/manual sign-off still required before merge:** auth/password recovery, create/edit/delete tx (single/split/transfer), recurring mark-paid, wallet CRUD, goal contribute, import, receipts, budgets/goals/plans/debts/investments/assets settings flows, post-nav refetch, optimistic rollback, idempotency/duplicate-submit, and legacy-data compatibility on real devices/network conditions.

## Release / Safety Notes

- No secrets added. No authz weakened. No migrations executed.
- Financial behavior changes were limited to integrity fixes; split-total change via PATCH is explicitly rejected to preserve the stated invariant.
- Do not merge without the runtime E2E/manual matrix above.