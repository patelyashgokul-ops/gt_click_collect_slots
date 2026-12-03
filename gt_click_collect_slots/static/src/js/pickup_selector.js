import { Interaction } from '@web/public/interaction';
import { registry } from '@web/core/registry';
import { _t } from '@web/core/l10n/translation';
import { patch } from '@web/core/utils/patch';
import { Checkout } from '@website_sale/interactions/checkout';
import '@website_sale_stock/interactions/checkout';
import '@website_sale_collect/interactions/checkout';

export class PickupSelector extends Interaction {
    static selector = '.gt-pickup-selector';
    dynamicContent = {
        '.gt-date': { 't-on-change': this.renderSlots },
        '.gt-slots': { 't-on-click': this.reserve },
        '.gt-refresh': { 't-on-click': this.refresh },
        '.gt-extend': { 't-on-click': this.extend },
    };
    setup() {
        this.sequence = 0;
        this.slots = [];
        this.deadline = 0;
        this.busy = false;
    }
    start() {
        this.refresh();
        const timer = setInterval(() => this.tick(), 1000);
        this.registerCleanup(() => clearInterval(timer));
        const scheduleRefresh = () => {
            clearTimeout(this.refreshTimer);
            this.refreshTimer = setTimeout(() => this.refresh(), 400);
        };
        const observer = new MutationObserver(scheduleRefresh);
        const form = document.getElementById('o_delivery_form');
        if (form) observer.observe(form, {childList: true, subtree: true, characterData: true});
        this.registerCleanup(() => { observer.disconnect(); clearTimeout(this.refreshTimer); });
        document.addEventListener('gt-pickup-native-updated', scheduleRefresh);
        this.registerCleanup(() => document.removeEventListener('gt-pickup-native-updated', scheduleRefresh));
        const visible = () => { if (!document.hidden) this.refresh(); };
        document.addEventListener('visibilitychange', visible);
        this.registerCleanup(() => document.removeEventListener('visibilitychange', visible));
    }
    text(selector, value) { this.el.querySelector(selector).textContent = value || ''; }
    async request(path, params = {}) {
        const response = await fetch(path, {method: 'POST', credentials: 'same-origin',
            body: new URLSearchParams({...params, csrf_token: odoo.csrf_token})});
        const data = await response.json();
        if (!response.ok || data.error) throw new Error(data.error || _t('Unable to update pickup scheduling.'));
        return data;
    }
    async refresh() { await this.update('/shop/pickup/slots'); }
    async extend() { await this.update('/shop/pickup/extend'); }
    async reserve(event) {
        const button = event.target.closest('button[data-slot]');
        if (!button || this.busy) return;
        await this.update('/shop/pickup/reserve', {slot: button.dataset.slot});
    }
    async update(path, params) {
        const sequence = ++this.sequence;
        this.busy = true;
        this.el.setAttribute('aria-busy', 'true');
        this.text('.gt-message', _t('Checking pickup availability…'));
        try {
            const data = await this.waitFor(this.request(path, params));
            if (sequence !== this.sequence) return;
            this.el.hidden = !data.managed;
            if (!data.managed) return;
            this.slots = data.slots;
            this.selected = data.selected;
            this.showExpiry = data.show_expiry;
            this.deadline = data.expires_in == null ? 0 : performance.now() + data.expires_in * 1000;
            this.text('.gt-store', data.store);
            this.text('.gt-address', data.address);
            this.text('.gt-instructions', data.instructions);
            this.text('.gt-information', data.information);
            this.text('.gt-selected', data.selected ? _t('Selected pickup time: %s', data.selected_label) : '');
            this.text('.gt-message', data.slots.length ? _t('Times shown in %s. Availability is confirmed when reserved.', data.timezone) : _t('No pickup times are currently available. Please contact the store or try again later.'));
            const dateSelect = this.el.querySelector('.gt-date');
            const previous = dateSelect.value;
            dateSelect.replaceChildren();
            for (const day of [...new Set(data.slots.map(slot => slot.date))]) {
                const date = new Date(`${day}T12:00:00`);
                dateSelect.add(new Option(new Intl.DateTimeFormat(document.documentElement.lang || undefined, {weekday:'long', month:'long', day:'numeric'}).format(date), day));
            }
            if ([...dateSelect.options].some(option => option.value === previous)) dateSelect.value = previous;
            this.renderSlots();
            this.tick();
        } catch (error) {
            if (sequence === this.sequence) {
                this.el.hidden = false;
                this.text('.gt-message', error.message || _t('Network error. Refresh availability and try again.'));
            }
        } finally {
            if (sequence === this.sequence) { this.busy = false; this.el.removeAttribute('aria-busy'); }
        }
    }
    renderSlots() {
        const group = this.el.querySelector('.gt-slots');
        group.replaceChildren();
        const date = this.el.querySelector('.gt-date').value;
        const timeFormat = new Intl.DateTimeFormat(document.documentElement.lang || undefined,
            {hour: 'numeric', minute: '2-digit', timeZone: 'UTC'});
        const localTime = clock => timeFormat.format(new Date(`2000-01-01T${clock}:00Z`));
        for (const slot of this.slots.filter(slot => slot.date === date)) {
            const button = document.createElement('button');
            button.type = 'button';
            button.dataset.slot = slot.reference;
            const selected = slot.reference === this.selected;
            button.className = selected ? 'btn btn-primary' : 'btn btn-outline-primary';
            button.setAttribute('aria-pressed', String(selected));
            button.textContent = `${localTime(slot.start)} – ${localTime(slot.end)}`;
            if (slot.remaining !== undefined) {
                const capacity = document.createElement('small');
                capacity.className = 'd-block';
                capacity.textContent = _t('%s remaining', slot.remaining);
                button.append(capacity);
            }
            group.append(button);
        }
    }
    tick() {
        const remaining = Math.max(0, Math.ceil((this.deadline - performance.now()) / 1000));
        this.el.querySelector('.gt-extend').hidden = !this.showExpiry || !this.deadline || !remaining || remaining > 120;
        this.text('.gt-countdown', this.showExpiry && this.deadline ? (remaining ? _t('Your pickup time is reserved for %s:%s.', String(Math.floor(remaining/60)).padStart(2,'0'), String(remaining%60).padStart(2,'0')) : _t('Your reservation expired. Choose and reserve an available time before paying.')) : '');
        if (this.deadline && remaining === 0) {
            this.deadline = 0;
            this.selected = false;
            this.text('.gt-selected', _t('Your reservation expired. Please select a pickup time again.'));
            this.refresh();
        }
    }
}
registry.category('public.interactions').add('gt_click_collect_slots.pickup_selector', PickupSelector);

// Verified native checkout reapplies delivery and pickup asynchronously on load.
// Refresh after those promises resolve, including when an early response hid the
// selector while the cart temporarily had no pickup address. No polling is used.
patch(Checkout.prototype, {
    async _updateDeliveryMethod(...args) {
        const result = await super._updateDeliveryMethod(...args);
        document.dispatchEvent(new CustomEvent('gt-pickup-native-updated'));
        return result;
    },
    async _setPickupLocation(...args) {
        const result = await super._setPickupLocation(...args);
        document.dispatchEvent(new CustomEvent('gt-pickup-native-updated'));
        return result;
    },
});
