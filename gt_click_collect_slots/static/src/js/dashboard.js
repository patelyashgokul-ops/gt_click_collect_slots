/** @odoo-module **/
import { Component, onWillStart, onWillUnmount, proxy, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { _t } from "@web/core/l10n/translation";
import { user } from "@web/core/user";
import { deserializeDate, deserializeDateTime, formatDate, formatDateTime } from "@web/core/l10n/dates";

export class PickupDashboard extends Component {
    static template = "gt_click_collect_slots.Dashboard";
    props = useProps(standardActionServiceProps);
    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.state = proxy({ filters: { period: "today", location_id: false, company_id: false, employee_id: false },
            data: null, loading: true, error: "" });
        this.sequence = 0;
        this.validFilters = null;
        this.cards = [
            ["total", _t("Scheduled bookings")], ["awaiting", _t("Awaiting preparation")],
            ["preparing", _t("Preparing")], ["ready", _t("Ready for collection")],
            ["collected", _t("Collected in cohort")], ["overdue", _t("Overdue pickups")],
            ["no_show", _t("Current no-shows")], ["cancelled", _t("Cancelled bookings")],
            ["holds", _t("Active checkout holds")], ["exceptions", _t("Open booking exceptions")],
            ["unassigned", _t("Unassigned preparations")], ["failures", _t("Notification failures · event date")],
            ["shortages", _t("Unresolved stock shortages")], ["prep_overdue", _t("Overdue preparations")],
        ];
        this.periods = [["today", _t("Today")], ["tomorrow", _t("Tomorrow")], ["week", _t("This week")],
            ["month", _t("This month")], ["7days", _t("Last 7 days")], ["30days", _t("Last 30 days")], ["custom", _t("Custom range")]];
        this.labels = {
            booked: _t("Awaiting preparation"), preparing: _t("Preparing"), ready: _t("Ready for collection"),
            collected: _t("Collected"), no_show: _t("No-show"), held: _t("Checkout hold"), cancelled: _t("Cancelled"),
            expired: _t("Expired"), active: _t("Active"), locked: _t("Locked"), invalidated: _t("Invalidated"),
            consumed: _t("Consumed"), created: _t("Created"), queued: _t("Mail queued"), processed: _t("Mail processing completed"),
            failed: _t("Failed"), retry_pending: _t("Retry pending"), disabled: _t("Disabled"), unavailable: _t("Unavailable"),
            exception: _t("Review required"), shortage: _t("Stock shortage"), available: _t("Stock prepared"),
            preparation: _t("Preparation required"), no_show_recovered: _t("No-show recoveries"),
            verification_failed: _t("Failed verification events"), credential_locked: _t("Credential lock events"),
            credential_regenerated: _t("Authorized replacements"), native_handover_failed: _t("Native handover failures"),
        };
        onWillStart(() => this.refresh());
        onWillUnmount(() => { this.sequence++; });
    }
    number(value, digits = 0) {
        return value === null || value === undefined ? _t("N/A") : new Intl.NumberFormat(user.lang?.replace("_", "-"), { maximumFractionDigits: digits }).format(value);
    }
    date(value) { return formatDate(deserializeDate(value)); }
    timestamp(value) { return formatDateTime(deserializeDateTime(value)); }
    entries(value) { return Object.entries(value || {}); }
    status(value) { return this.labels[value] || value; }
    percent(value) { return value === null || value === undefined ? _t("N/A") : `${this.number(value, 1)}%`; }
    async change(event) {
        const key = event.target.name;
        this.state.filters[key] = key.endsWith("_id") ? Number(event.target.value) || false : event.target.value;
        if (key === "company_id") {
            this.state.filters.location_id = false;
            this.state.filters.employee_id = false;
        }
        if (key === "location_id") { this.state.filters.employee_id = false; }
        if (this.state.filters.period === "custom" && (!this.state.filters.date_from || !this.state.filters.date_to)) { return; }
        await this.refresh();
    }
    async refresh() {
        const request = ++this.sequence;
        const filters = { ...this.state.filters };
        this.state.loading = true;
        this.state.error = "";
        try {
            const data = await this.orm.call("gt.pickup.dashboard", "get_dashboard", [], { filters });
            if (request !== this.sequence) { return; }
            this.state.data = data;
            this.validFilters = filters;
        } catch {
            if (request !== this.sequence) { return; }
            this.state.error = _t("Could not refresh Click & Collect. Check your filters and try again. Previous results may be out of date.");
        } finally {
            if (request === this.sequence) { this.state.loading = false; }
        }
    }
    async openMetric(metric) {
        if (!this.validFilters || this.state.loading || this.state.error) { return; }
        try {
            const action = await this.orm.call("gt.pickup.dashboard", "open_metric", [], { metric, filters: this.validFilters });
            await this.action.doAction(action);
        } catch { this.notification.add(_t("The report could not be opened. Please refresh and try again."), { type: "warning" }); }
    }
    openBooking(id) {
        return this.action.doAction({ type: "ir.actions.act_window", res_model: "gt.pickup.booking", res_id: id, views: [[false, "form"]] });
    }
    openAction(id) { return this.action.doAction(`gt_click_collect_slots.${id}`); }
    trendWidth(value) {
        const maximum = Math.max(1, ...this.state.data.trends.map(row => Math.max(row.booked, row.actual)));
        return `width:${Math.max(0, value / maximum * 100)}%`;
    }
}
registry.category("actions").add("gt_pickup_dashboard", PickupDashboard);
