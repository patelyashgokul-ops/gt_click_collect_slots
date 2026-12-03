# Click & Collect Slots

Golok Technology · 20.0.6.0.0 · Odoo 20 Community · USD 129 · OPL-1

Capacity-based pickup scheduling, order preparation and secure OTP collection,
extending native Click & Collect, sale orders, payments and inventory.

Configure multiple warehouses, working hours, closures, lead time and booking
horizons. Customers reserve a slot during native checkout and can reschedule
eligible bookings before preparation begins. Staff prepare native inventory,
complete physical checks, mark ready and collect through a single-use code.
Managers review shortages, late payments, no-shows, notifications and reports.

Start with [Installation](documentation/INSTALLATION.md), then the
[User guide](documentation/USER_GUIDE.md). The [Support guide](documentation/TROUBLESHOOTING.md)
and [Operational reference](documentation/REFERENCE.md) explain recovery and metric definitions.

Dependencies: website_sale_collect, website_sale_stock, website_sale, sale_stock,
stock, delivery, payment, mail, portal and web, from Odoo Community.
Supported physical-stock routes: the same warehouse's standard one-step,
pick/ship and pick/pack/ship routes. Complete required internal transfers before
ready status. No partial collection, dropship, manufacturing, transit or ambiguous
custom routes. Non-storable consumables and consignment require review.

Deployment requires a shared external GT_PICKUP_OTP_SECRET, native inventory and
sales permissions, enabled website pickup scheduling, outgoing email and active
scheduled actions. No Enterprise dependency. No custom payment processor,
automatic refunds, automatic no-show order cancellation, SMS, WhatsApp, custom POS
checkout, mobile app, AI forecasting or external BI.

The Apps Store page is provisional pending publisher design acceptance.
This release candidate must not be treated as publication approval.

Support and demo: patelyash.gokul@gmail.com
