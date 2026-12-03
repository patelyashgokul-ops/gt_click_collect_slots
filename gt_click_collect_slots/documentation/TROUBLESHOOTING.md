# Troubleshooting and support

Use authorized UI workflows. Never disable collection guards, edit database rows or reset counters.

## Pickup slots not appearing

Likely cause: Scheduling disabled, wrong website or policy.

Diagnostic: Check native carrier/store, website setting, active policy and horizon.

Resolution: Manager corrects applicability and generates upcoming slots.

Contact support if the issue persists after these steps or native records disagree with booking status.

## Native pickup unavailable

Likely cause: Carrier not published or warehouse unavailable.

Diagnostic: Review native in-store delivery method and allowed warehouses.

Resolution: Administrator configures native pickup first.

Contact support if the issue persists after these steps or native records disagree with booking status.

## Incorrect warehouse configuration

Likely cause: Order carrier/store and policy differ.

Diagnostic: Compare company, warehouse, shipping pickup and route.

Resolution: Manager corrects supported configuration; do not change committed identity.

Contact support if the issue persists after these steps or native records disagree with booking status.

## Store closed

Likely cause: Schedule, closure, timezone or lead time excludes date.

Diagnostic: Review local working intervals and holidays.

Resolution: Manager changes eligible future policy, preserving existing commitments.

Contact support if the issue persists after these steps or native records disagree with booking status.

## Slot capacity exhausted

Likely cause: Committed orders or unexpired holds use all places.

Diagnostic: Refresh authorized slot availability.

Resolution: Choose another time; never override capacity constraints.

Contact support if the issue persists after these steps or native records disagree with booking status.

## Reservation expired

Likely cause: Checkout exceeded hold lifetime.

Diagnostic: Refresh availability and current order status.

Resolution: Customer reserves an available slot again.

Contact support if the issue persists after these steps or native records disagree with booking status.

## Payment after hold expiration

Likely cause: Native success arrived too late to reacquire capacity.

Diagnostic: Review payment and scheduling exception separately.

Resolution: Manager assigns valid capacity; payment stays authoritative; no automatic refund.

Contact support if the issue persists after these steps or native records disagree with booking status.

## Customer cannot reschedule

Likely cause: Preparation started, cutoff passed, or setting disabled.

Diagnostic: Review state, cutoff, website and same-store eligibility.

Resolution: Manager uses authorized recovery when applicable.

Contact support if the issue persists after these steps or native records disagree with booking status.

## Missing native stock operation

Likely cause: Unsupported route or sale procurement incomplete.

Diagnostic: Open native sale/transfers with native permissions.

Resolution: Inventory manager resolves procurement; use supported same-warehouse routes.

Contact support if the issue persists after these steps or native records disagree with booking status.

## Insufficient stock

Likely cause: Full quantities are not physically available/reserved.

Diagnostic: Review shortage checklist and native availability.

Resolution: Receive/replenish and reserve natively, then repeat checks.

Contact support if the issue persists after these steps or native records disagree with booking status.

## Invalid lot or serial

Likely cause: Tracking absent, inconsistent or duplicated.

Diagnostic: Inspect native move lines and required quantities.

Resolution: Inventory user supplies valid native tracking and repeats checks.

Contact support if the issue persists after these steps or native records disagree with booking status.

## Cannot mark order ready

Likely cause: Incomplete internal operations/checks or invalid commitment.

Diagnostic: Review operational issue and native upstream operations.

Resolution: Complete native preparation, recheck and confirm physical checks.

Contact support if the issue persists after these steps or native records disagree with booking status.

## Missing OTP secret

Likely cause: Service environment missing/short or workers disagree.

Diagnostic: Administrator checks secret presence/consistency without logging values.

Resolution: Set a stable shared secret and restart all workers; rotate/invalidate as documented.

Contact support if the issue persists after these steps or native records disagree with booking status.

## Customer did not receive email

Likely cause: Invalid recipient/sender, SMTP failure or filtering.

Diagnostic: Review sanitized notification state and native mail service as administrator.

Resolution: Correct address/server; manager replaces code; inspect isolated capture; no inbox guarantee.

Contact support if the issue persists after these steps or native records disagree with booking status.

## OTP expired

Likely cause: Absolute lifetime or collection window ended.

Diagnostic: Review safe expiry metadata and store-local slot.

Resolution: Manager replaces only within valid ready window; otherwise controlled review/reschedule.

Contact support if the issue persists after these steps or native records disagree with booking status.

## OTP locked

Likely cause: Maximum attempts reached.

Diagnostic: Review safe status and booking abuse limit.

Resolution: Manager eligible replacement after cooldown; administrator investigates exhausted lifetime limit.

Contact support if the issue persists after these steps or native records disagree with booking status.

## Previous code rejected

Likely cause: Regenerated, invalidated, consumed or secret rotated.

Diagnostic: Use only latest ready email; review current safe status.

Resolution: Manager eligible replacement; never recover old code or reset security counters.

Contact support if the issue persists after these steps or native records disagree with booking status.

## Native handover failed

Likely cause: Stock, tracking, permission or additional native input required.

Diagnostic: Inspect booking issue and native transfers without manual final validation.

Resolution: Resolve inventory, repeat physical checks/readiness and secure collection.

Contact support if the issue persists after these steps or native records disagree with booking status.

## Notification retry failed

Likely cause: Retry limit reached or secret message cannot retry.

Diagnostic: Review sanitized event kind/state and email configuration.

Resolution: Manager replaces eligible secret code; contact support for exhausted ordinary retries.

Contact support if the issue persists after these steps or native records disagree with booking status.

## Dashboard shows no records

Likely cause: Filters exclude cohort or no authorized store.

Diagnostic: Review dates, company context, store timezone and assigned location.

Resolution: Select valid scope; refresh; manager corrects store assignment.

Contact support if the issue persists after these steps or native records disagree with booking status.

## User cannot access pickup location

Likely cause: Missing role/store/company or native rights.

Diagnostic: Administrator reviews active companies and explicit store assignment.

Resolution: Grant only required role/store/native rights.

Contact support if the issue persists after these steps or native records disagree with booking status.

## Incorrect timezone display

Likely cause: Store timezone differs from user timezone.

Diagnostic: Compare store-local label with native datetime viewer timezone.

Resolution: Correct future policy before booking; retain historical identities.

Contact support if the issue persists after these steps or native records disagree with booking status.

Send version, safe reproduction steps, store timezone, sanitized error and timestamps to patelyash.gokul@gmail.com. Never attach secrets, codes, digests, access-token URLs or real customer data.
