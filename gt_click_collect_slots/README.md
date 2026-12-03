# Click & Collect Slots — phase 1 development

Golok Technology · Odoo 20 Community · USD 129 · OPL-1

Extends native website_sale_collect warehouse pickup. Configure one policy per warehouse/company, opening intervals in integer local minutes, and closures. Generate dated slots with the internal scheduling service. The cron generates upcoming slots and expires holds in bounded batches.

This is a development foundation, not a publishable complete product. Website checkout, payment callbacks, preparation, OTP, protected handover, notifications, portal and dashboard are intentionally absent. Never deploy until the phase report lists all required acceptance tests as passed.

Private service contracts: gt.pickup.slot._generate(location), gt.pickup.booking._hold(order, slot), booking._confirm(), booking._extend_hold(), booking._reschedule(destination), booking._cancel(reason). Private methods cannot be invoked through ordinary RPC. Current reservation entry requires a pickup manager or system environment. Later controllers must authenticate the current order before narrowly entering a privileged service boundary.

UTC datetimes are stored without tzinfo, following Odoo conventions. DST gap and fold boundaries are skipped; intervals whose elapsed time differs from configured duration are skipped. Holds consume capacity only before expiry. All committed states retain historical capacity. No action in this phase can enter preparing, ready, collected or no_show.

Location row updates serialize configuration and reservation mutations under PostgreSQL repeatable-read. Slot row updates add a second capacity mutex. Retry serialization failures at the complete request transaction boundary; never retry only the failed SQL statement. Business methods never commit.

Changes to protected policy fields are rejected when booking history exists. Schedule and closure changes are conservatively rejected while any active or committed reservation exists. Archive policies; do not delete history. This conservative restriction requires refinement before release.

See .test/source_inspection.md, .test/phase_01_report.md and .test/requirements_traceability.md for evidence and limitations.
