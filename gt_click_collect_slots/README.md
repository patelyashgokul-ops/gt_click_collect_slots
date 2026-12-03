# Click & Collect Slots

**Golok Technology · Odoo 20 Community · USD 129 · OPL-1**

This addon extends native `website_sale_collect` warehouse pickup with a secure scheduling foundation. It does not replace native sales, warehouse selection, payments or stock records.

## Phase 2 checkout workflow

Website settings now provide pickup scheduling, self-service rescheduling, instructions, remaining capacity, reservation countdown and customer information. Scheduling is disabled by default. Creating a scheduling policy marks its warehouse as managed; an archived/missing policy or disabled website blocks new managed pickup checkout instead of silently allowing an unscheduled order. Standard shipping and native warehouses outside addon scope retain their standard workflow. Existing managed commitments remain guarded when scheduling is disabled.

Customers choose their store through native Click & Collect, then reserve a generated pickup time in the checkout selector. Availability is informational and bounded to 200 returned times from at most 2,000 generated candidates. Holds reserve one order place and survive reload/retry. Replacing a slot retains the original expiry; explicit extensions are capped at 60 minutes from hold creation. Failed/cancelled payment attempts leave a valid hold until its existing expiry; there is no automatic extension. Expired holds require a new reservation before initiating another payment attempt.

Native sale confirmation commits the booking, including native zero-value checkout and supported pending pay-on-site transactions. Partial authorization and ordinary pending payments follow native rules. A late payment attempts capacity reacquisition at the requested time; if it cannot succeed, the native order/payment are retained and a scheduling exception blocks outbound customer handover. Managers with native sale-order access use **Scheduling review → Pickup scheduling → Assign pickup time** to choose an eligible time and give a resolution reason. Capacity cannot be overridden. Recovery also supports a committed order without an original reservation.

Confirmation and authorized native portal orders show accurate pickup details. Authorized customers can reschedule booked pickups at the same store, before the cutoff, when enabled. Native sale cancellation cancels eligible held/booked reservations. These flows create no extra orders, payments or stock reservations. Preparation, notifications, readiness, OTP, complete portal dashboards and secure collection remain later phases. This development addon is not ready for production publication.

Phase 2 implementation, test commands and limitations are recorded in `.test/phase_02_report.md`, `.test/phase_02_test_results.txt` and `.test/requirements_traceability.md`.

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

Reservation mutations lock the sales order identity first, then the location, booking and affected slots. Slot locks are acquired in ID order. Sales-order and location row updates force stale PostgreSQL repeatable-read transactions to fail serialization; Odoo must retry the **whole transaction**. Configuration/generation uses the same location mutex and ordered slots. No business method commits or uses Python process locks. Draft website identity changes release temporary holds; committed pickup identity remains protected. Native same-carrier price refresh preserves and revalidates its hold.

One explicit shared native sequence provides unique references across companies. PostgreSQL protects absolute slot identities and one active/committed reservation per order with a partial unique index. Audit details are bounded, strip markup/control characters and redact labelled credentials. OTPs and payment secrets are never created or logged by this phase.

## Scheduled actions

Generation runs every 15 minutes on a fresh installation, rotating through five least-recently-processed policies and creating at most 1,000 new slots per policy per invocation. Larger horizons populate incrementally without starving later policies. Expiry runs every five minutes in batches of 200, ordered by expiry. System execution scopes each policy/booking to its company. Existing cron schedules are retained on upgrade.

## Integration boundary for later phases

Preparation/assignment workflows, stock readiness, OTP-based handover, customer notifications, a complete portal dashboard and analytics remain outside Phase 2. The current outbound guard enforces scheduling consistency only. The complete commercial product is not ready to publish.

Controllers derive the current order from native session/token ownership before using a narrowly scoped system service. Never accept arbitrary customer/order/website/warehouse identifiers as authorization. Booking confirmation requires an eligible native sale-state in-store order; it never fabricates settlement.

A successful asynchronous payment after expiry remains successful in native Odoo. Capacity reacquisition uses a savepoint; if unavailable, an operational exception blocks final customer handover. An expired exception can be resolved after an eligible replacement booking at the same location is confirmed, or through standard order cancellation. Automatic refunds and payment cancellation are excluded; native sale cancellation retains its standard stock/invoice behavior.

## Verification

Odoo-discovered tests and reusable native fixtures are in `tests/`. Development runners, logs, screenshots and reports are under `.test/`. Run tests only on disposable databases; the standalone concurrency runners accept `gt_cc_phase01_*` and `gt_cc_phase02_*` development databases. They use independent PostgreSQL connections, a synchronization barrier and Odoo's actual transaction retry function. Browser verification uses an existing development Playwright installation; it is not a runtime addon dependency.

See `.test/phase_01_report.md`, `.test/phase_01_test_results.txt`, `.test/source_inspection.md` and `.test/requirements_traceability.md` for exact commands, evidence and future-phase statuses.
