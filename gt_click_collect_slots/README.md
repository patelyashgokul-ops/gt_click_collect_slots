# Click & Collect Slots

**Golok Technology · Odoo 20 Community · USD 129 · OPL-1**

This addon extends native `website_sale_collect` warehouse pickup with a secure scheduling foundation. It does not replace native sales, warehouse selection, payments or stock records.

## Phase 1 functionality

- One active scheduling policy per company and warehouse, with explicit website applicability.
- Integer-minute opening intervals, lunch breaks, holidays and partial/multiple-day closures.
- UTC slots, store-timezone labels, capacity totals and incremental, idempotent generation.
- Temporary holds, bounded extensions, native-order booking confirmation, atomic same-location rescheduling, cancellation and hold expiry.
- Protected booking history, append-only audit events, overdue indicators and exception/resolution services.
- Pickup Operator and Pickup Manager groups, company restrictions and authorized-location operator visibility.
- Native backend lists/forms, slot calendar, smart buttons, manager cancellation/rescheduling/exception wizard and scheduled actions.

## Installation and configuration

Install on the inspected Odoo 20 Community source with `website_sale_collect` and the manifest's native dependencies. This source uses the unified Odoo 20 `ir.access` API; historical `ir.rule`/`ir.model.access` files are incompatible.

Configure the standard native in-store delivery method and its stores first. Under **Click & Collect → Configuration**, create a warehouse policy, opening intervals and closures. Times are whole local minutes after midnight: 540 means 09:00 and 1020 means 17:00. A zero capacity override means the location default; positive overrides replace it. Intervals may end at minute 1440, but cannot span multiple days.

Use **Generate upcoming slots** or let the system cron generate slots. Managers can open the scheduling policy from the standard warehouse form. Operators see only locations assigned to them and their bookings/slots; managers administer locations within their active, permitted companies. No additional permissions on standard sales or stock records are granted by these groups.

## Data and configuration integrity

Datetimes follow Odoo's naive UTC convention. Stored local dates and explicit store-timezone labels avoid confusing store time with a staff member's own Odoo timezone. DST gaps and ambiguous boundary times are skipped; intervals whose absolute duration differs from the configured duration are skipped too. This intentionally omits both occurrences of an ambiguous local interval.

Configuration edits reconcile unused future slots, closing obsolete intervals and reactivating exact existing identities. Reserved intervals cannot be removed or have capacity reduced below their effective usage. Unsafe edits roll back with an actionable error; managers must reschedule/cancel affected reservations first. Past slots are retained. Company identity cannot change, and warehouse/timezone/website identity is protected once booking history exists. Archive configuration instead of deleting it.

An unexpired hold consumes one order place. Expired holds consume zero immediately, independently of cron cleanup. Booked, preparing, ready, collected and no-show states retain historical capacity; cancelled and expired records release it. Only held, booked, cancelled and expired transitions are implemented in this phase. No readiness or collection action is exposed.

## Service and transaction contract

Private services require a pickup manager with native order read access, or a trusted system environment scoped to the verified company. Ordinary RPC cannot call private methods. Direct booking/slot CRUD and protected state writes are rejected even when arbitrary context flags are supplied. The narrow public manager wizard invokes the same validated private services.

- `gt.pickup.slot._generate(location)` / `_available(order, location)`
- `gt.pickup.booking._hold(order, slot)`
- `booking._extend_hold()`, `_confirm()`, `_release(reason)`, `_cancel(reason)`
- `booking._reschedule(destination, reason=None)`, `_revalidate()`
- `booking._flag_exception(reason)`, `_resolve_exception(reason)`

Reservation mutations lock the sales order identity first, then the location, booking and affected slots. Slot locks are acquired in ID order. Sales-order and location row updates force stale PostgreSQL repeatable-read transactions to fail serialization; Odoo must retry the **whole transaction**. Configuration/generation uses the same location mutex and ordered slots. No business method commits or uses Python process locks. Standard pickup identity fields on an order are protected while a consuming reservation exists.

One explicit shared native sequence provides unique references across companies. PostgreSQL protects absolute slot identities and one active/committed reservation per order with a partial unique index. Audit details are bounded, strip markup/control characters and redact labelled credentials. OTPs and payment secrets are never created or logged by this phase.

## Scheduled actions

Generation runs every 15 minutes on a fresh installation, rotating through five least-recently-processed policies and creating at most 1,000 new slots per policy per invocation. Larger horizons populate incrementally without starving later policies. Expiry runs every five minutes in batches of 200, ordered by expiry. System execution scopes each policy/booking to its company. Existing cron schedules are retained on upgrade.

## Integration boundary for later phases

Checkout UI/controllers, payment callbacks, preparation/assignment workflows, OTP, protected stock handover, notifications, portal and dashboard remain deliberately outside phase 1. The complete commercial product is not ready to publish.

Future controllers must derive the current order from authenticated session/token ownership before using a narrowly scoped system service. Never accept arbitrary customer/order/website/warehouse identifiers as authorization. Booking confirmation requires an eligible native sale-state in-store order; it never fabricates settlement.

A successful asynchronous payment after expiry must remain successful in native Odoo. Attempt safe reacquisition in a savepoint; if unavailable, flag an operational exception and prevent fulfillment in the later stock integration. Never roll back a legitimate callback merely because capacity was lost. An expired exception can be resolved after an eligible replacement booking at the same location is confirmed, or through standard order cancellation. Automatic refunds and stock cancellation are excluded.

## Verification

Odoo-discovered tests and reusable native fixtures are in `tests/`. Development runners, logs, screenshots and reports are under `.test/`. Run tests only on disposable databases; the standalone concurrency runner rejects database names outside `gt_cc_phase01_*`. It uses independent PostgreSQL connections, a synchronization barrier and Odoo's actual transaction retry function. Browser verification uses an existing development Playwright installation; it is not a runtime addon dependency.

See `.test/phase_01_report.md`, `.test/phase_01_test_results.txt`, `.test/source_inspection.md` and `.test/requirements_traceability.md` for exact commands, evidence and future-phase statuses.
