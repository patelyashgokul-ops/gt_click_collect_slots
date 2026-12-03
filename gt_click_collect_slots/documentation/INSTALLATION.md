# Installation and deployment

## Prerequisites

Use Odoo 20 Community and its supported Python/PostgreSQL environment. Back up
the database and filestore before installing/updating. Provide a staging database
with outbound SMTP isolated from real customers. This addon uses Odoo 20's
unified `ir.access` declarations; it is incompatible with older Odoo versions.
Required native dependencies are listed in the manifest and README.

## Install

1. Extract the ZIP so an addons directory contains `gt_click_collect_slots/__manifest__.py`.
2. Add that parent directory to the Odoo service's `addons_path`. Keep exactly
   one copy of this technical addon in the configured paths.
3. Configure the shared verification secret as described below, then restart Odoo.
4. Update the Apps list with administrator access and install **Click & Collect Slots**.
   Alternatively use the supported Odoo executable with `-d <database> -i
   gt_click_collect_slots --stop-after-init` and your normal configuration.
5. Confirm Click & Collect menus, scheduled actions and backend/website assets load.

## Verification secret

Generate at least 32 random bytes using a secure deployment tool, for example
Python `secrets.token_hex(32)`. Store the value in your service secret manager as
`GT_PICKUP_OTP_SECRET`; do not store it in this addon, business records or logs.
Every web, cron and background worker must inherit the SAME stable value.
Restart all processes after configuration. Missing/short configuration blocks
code issuance and collection with a configuration error; there is no fallback.

For rotation, pause collection and stop all workers, replace the shared secret,
and restart all workers together. Run **Pickup: credential expiry and reminders**
maintenance (the scheduled action's display name may be localized). Old-key
verification and sending are immediately rejected. Managers regenerate codes
for eligible ready bookings; old codes never reactivate. Do not mix old/new keys.
See the Operational reference for exact cooldowns, limits and mail privacy.

## Native pickup and policy setup

1. Configure Inventory warehouses and stock routes using native Odoo.
2. Configure the native in-store delivery method and its allowed stores in Website/eCommerce.
3. Give staff **Pickup Operator** or **Pickup Manager** plus appropriate native
   Sales and Inventory rights. Assign stores explicitly on each pickup location;
   pickup groups do not grant inventory administration. Managers also require store assignment.
4. Open **Click & Collect → Configuration → Pickup Locations**. Choose company,
   warehouse, allowed websites, timezone and instructions. Set capacity, duration,
   preparation minutes, advance horizon, hold lifetime, reschedule cutoff and grace.
5. Add Working hours: `540` = 09:00, `1080` = 18:00. Add separate intervals around
   lunch breaks. Capacity override zero inherits the policy. Add full-day or
   partial-day closures in **Holidays and closures**. Generate upcoming slots.
6. In Website settings enable pickup scheduling, capacity/countdown display and
   eligible customer rescheduling as desired. Enable the native pickup carrier.
7. Set company email or the policy's notification sender and configure native
   outgoing mail/SMTP with a matching authorized sender. Use TLS and a valid
   public base URL; check portal links in captured test mail.
8. In administrator scheduled actions, check slot generation (15 minutes), hold
   expiry (5 minutes), operations review, credential/reminder maintenance and
   notification maintenance. Keep native mail queue processing enabled.
   Existing schedules are preserved during upgrades; review them after update.

## Initial checklist

- Correct company/warehouse/website, native pickup carrier and store-local timezone.
- Working intervals, holidays, capacity, lead time and horizon checked.
- Assigned manager/operators have required native sales/stock rights.
- Shared secret loaded by every worker; notification sender and SMTP tested.
- One fictional order completes checkout, preparation, ready notification and collection.
- Wrong code and direct native final validation are rejected; reports show actual collection.
- Scheduled actions active and monitoring configured; production request/SMTP body logging off.

## Upgrade and removal

Take database/filestore backup; rehearse in staging. Replace the addon, restart
workers, then run `-d <database> -u gt_click_collect_slots --stop-after-init` using
the normal Odoo service account/configuration. Review bookings, historical capacity,
credentials, native sales/inventory, menus and cron definitions before reopening.
See release evidence for the actual version scope tested; a same-version update
does not prove migration from an older schema.

Uninstall deletes addon-specific policies, bookings, credentials, notifications
and audit history and removes collection protections. Preserve required history
and complete a controlled transition of all operational managed pickups BEFORE
uninstalling. It is not a live recovery procedure. Native sales/payments/stock
remain governed by Odoo. Reinstallation does not reconstruct deleted history.

Support: patelyash.gokul@gmail.com. Send version, safe reproduction steps and
sanitized errors; never send secrets, codes, digests or portal access tokens.
