# Customer and store operations

## Administrator

Follow Installation: configure native pickup, locations, working schedules,
closures, capacity, shared secret and outgoing email. Assign Pickup roles and
native stock/sales rights; explicitly authorize each store. Complete a fictional
full collection before activating the public checkout. Monitor scheduled actions.

## Customer

1. Add products and open native checkout. Select the pickup delivery method/store.
2. Choose an available pickup date/time. The server confirms a temporary hold;
   the countdown does not promise a completed order. Complete standard checkout.
3. View pickup confirmation on the order/portal. Payment remains native Odoo.
4. When notified ready, bring the current collection code and follow store instructions.
5. Staff verify the code and hand over the complete order. Portal then shows Collected.
6. To change time, open the authorized order/portal rescheduling controls. Only
   eligible booked orders before preparation/cutoff can move, at the same store.
   A failed change preserves a valid existing booking. Contact the store otherwise.

## Pickup Operator

1. Open **Click & Collect → Operations → Preparation Queue** and review priorities.
2. Claim an unassigned booking when allowed, or use the manager's assignment.
3. Choose **Start Preparation**. Review required/reserved/missing quantities.
4. Use **Check Availability** and **Open Native Transfers** with native rights.
   Receive shortages and complete required internal picks/packs through native Odoo.
   Supply required lots/serials and full quantities. Internal preparation is not handover.
5. Physically check/pack products, then choose **Confirm Physical Checks**.
6. Choose **Mark Ready**. Valid readiness issues a six-digit code and queues the
   ready notification. Stock changes invalidate checks/readiness and the old code.
7. Choose **Collect Order**. Enter the customer's current code in the collection
   wizard and submit. Incorrect attempts persist and can lock the credential.
8. Confirm the wizard reports success and the booking is Collected. Native final
   inventory must have completed. Resolve inventory warnings and retry if it failed;
   never complete protected outbound transfers manually or hand over partially.
9. Duplicate collection is rejected. Returns use the legitimate native return flow.

## Pickup Manager

Use the preparation desk and **Dashboard** for authorized stores. Assign/reassign
with a reason; staff need native access independently. Use operational review for
shortages, readiness changes and late-payment scheduling exceptions. For a paid
order needing a time, use native Sales scheduling review and **Assign pickup time**;
capacity cannot be overridden and native payment is never automatically refunded.

Use **Replace collection code** for eligible ready bookings, with an allowed reason.
Wait for cooldown and hourly limits. The previous code is invalidated. There is no
manager OTP bypass or counter reset. Missing email/expired windows require review.

Review notification failures in the operations menus. Retry ordinary messages
within the bounded policy; secret-bearing notifications require code replacement.
Mail queue success is not proof of inbox delivery. Review no-show candidates only
after the grace period and only when the retailer was ready on time. Record a
reason. Recovery acquires valid new capacity and requires preparation again;
original history is retained. No-show does not cancel native orders or issue refunds.

Use **Reporting** for Booking Analysis, Slot Utilization, Preparation Performance,
Collection Performance, Employee Workload, Exception Analysis, No-show History,
Notification Status and Collection Security Status. Native exports require native
export permission and follow the same store/company restrictions. Filters and
metric definitions are in REFERENCE.md. Do not sum overlapping operational cards.

Support: patelyash.gokul@gmail.com.
