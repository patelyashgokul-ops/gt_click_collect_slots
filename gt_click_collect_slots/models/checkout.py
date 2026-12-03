"""Native checkout adapters. No provider state, stock reservation or payment writes."""
from datetime import timedelta
import json

import pytz
from odoo import api, fields, models
from odoo.exceptions import AccessError, MissingError, ValidationError
from .utils import safe_reason

# An RPC context cannot manufacture this object. Only the private native payment
# adapter supplies it; do not replace this with a client-settable boolean.
_PAYMENT_COMMIT = object()
_DELIVERY_REFRESH = object()


class Website(models.Model):
    _inherit = 'website'

    gt_slots_enabled = fields.Boolean(string='Enable Click & Collect Slots')
    gt_reschedule_enabled = fields.Boolean(string='Customer pickup rescheduling')
    gt_show_instructions = fields.Boolean(string='Display pickup instructions', default=True)
    gt_show_capacity = fields.Boolean(string='Display remaining availability')
    gt_show_expiry = fields.Boolean(string='Display reservation expiry', default=True)
    gt_booking_information = fields.Text(string='Customer booking information')


class Settings(models.TransientModel):
    _inherit = 'res.config.settings'

    gt_slots_enabled = fields.Boolean(related='website_id.gt_slots_enabled', readonly=False)
    gt_reschedule_enabled = fields.Boolean(related='website_id.gt_reschedule_enabled', readonly=False)
    gt_show_instructions = fields.Boolean(related='website_id.gt_show_instructions', readonly=False)
    gt_show_capacity = fields.Boolean(related='website_id.gt_show_capacity', readonly=False)
    gt_show_expiry = fields.Boolean(related='website_id.gt_show_expiry', readonly=False)
    gt_booking_information = fields.Text(related='website_id.gt_booking_information', readonly=False)


class Warehouse(models.Model):
    _inherit = 'stock.warehouse'

    gt_slots_managed = fields.Boolean(string='Require pickup scheduling', groups='base.group_user',
        help='Keeps scheduling mandatory even if the policy is missing or archived.')


class Location(models.Model):
    _inherit = 'gt.pickup.location'

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        records.warehouse_id.sudo().gt_slots_managed = True
        return records

    def init(self):
        super().init()
        # Preserve explicit scheduling scope for Phase 1 policies on upgrade.
        self.env.cr.execute('''UPDATE stock_warehouse SET gt_slots_managed=true
            WHERE id IN (SELECT warehouse_id FROM gt_pickup_location)''')


class Order(models.Model):
    _inherit = 'sale.order'

    gt_pickup_managed = fields.Boolean(readonly=True, copy=False)
    gt_pickup_exception = fields.Boolean(readonly=True, copy=False)
    gt_pickup_exception_reason = fields.Text(readonly=True, copy=False, groups='gt_click_collect_slots.group_manager')
    gt_pickup_exception_at = fields.Datetime(readonly=True, copy=False)
    gt_pickup_exception_location_id = fields.Many2one('gt.pickup.location', readonly=True, copy=False,
        check_company=True, groups='gt_click_collect_slots.group_manager',
        help='Validated pickup location when the scheduling issue was recorded.')
    gt_pickup_booking_ids = fields.One2many('gt.pickup.booking', 'sale_order_id')

    def write(self, vals):
        if {'gt_pickup_managed', 'gt_pickup_exception', 'gt_pickup_exception_reason', 'gt_pickup_exception_at',
                'gt_pickup_exception_location_id'}.intersection(vals):
            raise AccessError(self.env._('Pickup metadata is maintained by the scheduling service.'))
        return super().write(vals)

    @api.model_create_multi
    def create(self, vals_list):
        if any(any(k.startswith('gt_pickup_') and k != 'gt_pickup_revision' for k in vals) for vals in vals_list):
            raise AccessError(self.env._('Pickup metadata cannot be supplied manually.'))
        return super().create(vals_list)

    def _gt_metadata(self, values):
        if values.get('gt_pickup_exception') is False:
            values = dict(values, gt_pickup_exception_location_id=False)
        return super(Order, self.sudo()).write(values)

    def _gt_bookings(self):
        self.ensure_one()
        return self.env['gt.pickup.booking'].sudo().search([('sale_order_id', '=', self.id)])

    def _gt_location(self):
        self.ensure_one()
        return self.env['gt.pickup.location'].sudo().search([
            ('company_id', '=', self.company_id.id), ('warehouse_id', '=', self.warehouse_id.id),
        ], limit=1)

    def _gt_requires_slot(self):
        self.ensure_one()
        if self.gt_pickup_managed or self._gt_bookings().filtered(lambda b: b.state not in ('cancelled', 'expired') or b.exception):
            return True
        return bool(self.website_id and self.carrier_id.delivery_type == 'in_store'
                    and (self.warehouse_id.sudo().gt_slots_managed or self._gt_location()))

    def _gt_context(self, *, reschedule=False):
        """Called only after controller native session/document authorization."""
        self.ensure_one()
        website = self.website_id
        if not website or website.company_id != self.company_id or not website.gt_slots_enabled:
            raise ValidationError(self.env._('Pickup scheduling is unavailable. Please contact the store.'))
        location = self._gt_location()
        if not location or location.website_ids and website not in location.website_ids:
            raise ValidationError(self.env._('Pickup scheduling is not configured for this store.'))
        if self.carrier_id.delivery_type != 'in_store' or self.state not in (('sale',) if reschedule else ('draft', 'sent')):
            raise ValidationError(self.env._('This order is not eligible for pickup scheduling.'))
        if not any(line.product_uom_qty > 0 for line in self.order_line if not line.is_delivery and not line.display_type):
            raise ValidationError(self.env._('Your cart is empty.'))
        if not self._is_in_stock(self.warehouse_id.id):
            raise ValidationError(self.env._('Some products are unavailable in this store.'))
        return location

    def _gt_require_hold(self):
        self.ensure_one()
        if not self._gt_requires_slot():
            return
        self._gt_context()
        booking = self._gt_bookings().filtered(lambda b: b.state == 'held')[:1]
        if not booking or booking.exception:
            raise ValidationError(self.env._('Choose and reserve an available pickup time before continuing.'))
        booking._revalidate()

    def _is_cart_ready_for_payment(self):
        ready = super()._is_cart_ready_for_payment()
        try:
            self._gt_require_hold()
        except ValidationError as error:
            self._add_blocking_alert(str(error))
            return False
        return ready

    def _gt_select(self, slot_id, *, reschedule=False):
        location = self._gt_context(reschedule=reschedule)
        # Scope before elevation/lookup: a guessed id never authorizes a different policy.
        slot = self.env['gt.pickup.slot'].sudo().search([
            ('id', '=', slot_id), ('location_id', '=', location.id),
            ('company_id', '=', self.company_id.id),
        ], limit=1)
        if not slot:
            raise ValidationError(self.env._('This pickup time is unavailable. Refresh and choose another time.'))
        service = self.env['gt.pickup.booking'].sudo().with_company(self.company_id)
        service._order_lock(self.sudo())
        existing = self._gt_bookings().filtered(lambda b: b.state in ('held', 'booked'))[:1]
        if reschedule:
            if (not self.website_id.gt_reschedule_enabled or not existing or existing.state != 'booked'
                    or existing.exception or self.gt_pickup_exception
                    or fields.Datetime.now() >= existing.start_datetime-timedelta(minutes=location.cutoff_minutes)):
                raise ValidationError(self.env._('This booking cannot be rescheduled online.'))
            existing._reschedule(slot, reason='Customer self-service rescheduling')
            return existing
        if existing and existing.state == 'held' and existing.hold_expiry > fields.Datetime.now():
            existing._reschedule(slot, reason='Customer checkout selection')
            booking = existing
        else:
            booking = service._hold(self.sudo(), slot)
        self._gt_metadata({'gt_pickup_managed': True})
        return booking

    def _gt_availability(self, *, reschedule=False):
        location = self._gt_context(reschedule=reschedule)
        if reschedule:
            booking = self._gt_bookings().filtered(lambda b: b.state == 'booked')[:1]
            if (not self.website_id.gt_reschedule_enabled or not booking or booking.exception
                    or self.gt_pickup_exception or fields.Datetime.now() >= booking.start_datetime-timedelta(minutes=location.cutoff_minutes)):
                raise ValidationError(self.env._('This booking cannot be rescheduled online.'))
        # Pre-generated slots only; public requests never trigger calendar generation.
        slots = self.env['gt.pickup.slot'].sudo().with_company(self.company_id)._available(self.sudo(), location, result_limit=200)
        tz = pytz.timezone(location.timezone)
        result = []
        for slot in slots:
            start = pytz.UTC.localize(slot.start_datetime).astimezone(tz)
            end = pytz.UTC.localize(slot.end_datetime).astimezone(tz)
            item = {'reference': slot.id, 'date': start.strftime('%Y-%m-%d'),
                    'start': start.strftime('%H:%M'), 'end': end.strftime('%H:%M'),
                    'timezone': location.timezone, 'available': True}
            if self.website_id.gt_show_capacity:
                item['remaining'] = slot.available_capacity
            result.append(item)
        return result

    def _gt_release_cart(self, reason):
        for order in self.filtered(lambda o: o.state in ('draft', 'sent')):
            for hold in order._gt_bookings().filtered(lambda b: b.state == 'held'):
                hold._release(reason)
            # Keep commitment/exception guards, but ordinary delivery is no longer managed.
            if not order.gt_pickup_exception and not order._gt_bookings().filtered(lambda b: b.state == 'booked'):
                order._gt_metadata({'gt_pickup_managed': False})

    def _set_delivery_method(self, delivery_method, rate=None):
        if delivery_method != self.carrier_id:
            self._gt_release_cart('Native delivery method changed')
        elif self.env.context.get('keep_pickup_location') and self.state in ('draft', 'sent'):
            # Native price refresh unlinks the delivery line, transiently clearing
            # carrier_id, then recreates the same carrier. Preserve identity only
            # within this private operation and validate its completed result.
            result = super(Order, self.with_context(_gt_delivery_refresh=_DELIVERY_REFRESH))._set_delivery_method(delivery_method, rate=rate)
            for hold in self._gt_bookings().filtered(lambda b: b.state == 'held' and b.hold_expiry > fields.Datetime.now()):
                hold._revalidate()
            return result
        return super()._set_delivery_method(delivery_method, rate=rate)

    def _gt_is_identity_refresh(self):
        return self.env.context.get('_gt_delivery_refresh') is _DELIVERY_REFRESH and self.state in ('draft', 'sent')

    def set_pickup_location(self, pickup_location_data):
        self.ensure_one()
        try:
            incoming = json.loads(pickup_location_data)
        except (TypeError, ValueError):
            incoming = None
        same_pickup = (self.state in ('draft', 'sent') and isinstance(incoming, dict) and bool(incoming)
            and incoming == self.partner_shipping_id.pickup_location_data
            and incoming.get('id') == self.warehouse_id.id
            and self.carrier_id.delivery_type == 'in_store'
            and self.partner_shipping_id.pickup_delivery_method_id == self.carrier_id
            and self.warehouse_id.company_id == self.company_id)
        if same_pickup:
            # Preserve the shared order-first mutex before native address writes.
            self.env['gt.pickup.booking']._order_lock(self)
            identity = ('partner_id', 'company_id', 'warehouse_id', 'carrier_id', 'website_id')
            before = tuple(self[key].id for key in identity)
            # Native checkout reapplies the current store on every page load.
            # Only an identical pickup payload may refresh its technical address.
            result = super(Order, self.with_context(_gt_delivery_refresh=_DELIVERY_REFRESH)).set_pickup_location(pickup_location_data)
            if tuple(self[key].id for key in identity) != before:
                raise ValidationError(self.env._('Pickup refresh changed the order identity. Select the pickup store again.'))
            for hold in self._gt_bookings().filtered(lambda b: b.state == 'held' and b.hold_expiry > fields.Datetime.now()):
                hold._revalidate()
            return result
        self._gt_release_cart('Native pickup store selection changed')
        return super().set_pickup_location(pickup_location_data)

    def _cart_update_order_line(self, order_line, quantity, **kwargs):
        result = super()._cart_update_order_line(order_line, quantity, **kwargs)
        for order in self:
            holds = order._gt_bookings().filtered(lambda b: b.state == 'held')
            if holds:
                try:
                    order._gt_context()
                    holds._revalidate()
                except ValidationError:
                    order._gt_release_cart('Native cart eligibility changed')
        return result

    def _gt_exception(self, reason):
        self.ensure_one()
        if self.gt_pickup_exception:
            return
        booking = self._gt_bookings()[:1]
        location = booking.location_id or self._gt_location()
        self._gt_metadata({'gt_pickup_managed': True, 'gt_pickup_exception': True,
                           'gt_pickup_exception_reason': reason, 'gt_pickup_exception_at': fields.Datetime.now(),
                           'gt_pickup_exception_location_id': location.id})
        if booking:
            booking._flag_exception(reason)
        elif location := self._gt_location():
            self.env['gt.pickup.event']._append({'company_id': self.company_id.id,
                'location_id': location.id, 'event_type': 'exception',
                'details': safe_reason(f'Order {self.name}: {reason}')})
        manager = (booking.location_id or self._gt_location()).manager_id
        if manager:
            self.sudo().activity_schedule('mail.mail_activity_data_todo', user_id=manager.id,
                summary=self.env._('Review pickup scheduling'), note=self.env._('Assign an eligible pickup time using the pickup manager workflow.'))

    def _gt_commit(self):
        self.ensure_one()
        if not self._gt_requires_slot():
            return
        self._gt_metadata({'gt_pickup_managed': True})
        if self.gt_pickup_exception:
            return
        booking = self._gt_bookings().filtered(lambda b: b.state in ('booked', 'preparing', 'ready', 'collected', 'no_show'))[:1]
        if booking:
            return
        original = self._gt_bookings()[:1]
        try:
            with self.env.cr.savepoint():
                if not original or original.state not in ('held', 'expired'):
                    raise ValidationError('No eligible original pickup reservation')
                if original.state == 'held' and original.hold_expiry > fields.Datetime.now():
                    original._confirm()
                else:
                    reacquired = self.env['gt.pickup.booking'].sudo().with_company(self.company_id)._hold(self.sudo(), original.slot_id)
                    reacquired._confirm()
        except (ValidationError, AccessError, MissingError):
            self._gt_exception('Native order committed without an eligible pickup time. Manager review required.')

    def action_confirm(self):
        for order in self.sorted('id'):
            if order.state not in ('draft', 'sent') or not order._gt_requires_slot():
                continue
            self.env['gt.pickup.booking'].sudo()._order_lock(order.sudo())
            if self.env.context.get('_gt_payment_commit') is not _PAYMENT_COMMIT:
                # Backend confirmation also requires a valid hold; no public context bypass.
                if order.website_id:
                    order._gt_require_hold()
                else:
                    booking = order._gt_bookings().filtered(lambda b: b.state == 'held')[:1]
                    if not booking:
                        raise ValidationError(self.env._('A valid pickup reservation is required.'))
                    booking._revalidate()
        result = super().action_confirm()
        for order in self.filtered(lambda o: o.state == 'sale'):
            order.sudo().with_company(order.company_id)._gt_commit()
        return result

    def _action_cancel(self):
        for order in self:
            for booking in order._gt_bookings().filtered(lambda b: b.state in ('held', 'booked')):
                booking._cancel('Native sale order cancellation')
            if order._gt_bookings().filtered(lambda b: b.state == 'collected'):
                raise ValidationError(self.env._('Collected pickup orders require a return workflow.'))
        return super()._action_cancel()

    def _gt_handover_guard(self):
        for order in self:
            if not order._gt_requires_slot():
                continue
            self.env['gt.pickup.booking'].sudo()._order_lock(order.sudo())
            booking = order._gt_bookings().filtered(lambda b: b.state in ('booked', 'preparing', 'ready'))
            if order.gt_pickup_exception or len(booking) != 1 or booking.exception:
                raise ValidationError(self.env._('Pickup scheduling must be resolved before customer handover.'))
            booking._locked()
            if booking.company_id != order.company_id or booking.warehouse_id != order.warehouse_id or order.carrier_id.delivery_type != 'in_store' or (order.partner_shipping_id.pickup_location_data or {}).get('id') != booking.warehouse_id.id:
                raise ValidationError(self.env._('Pickup location is inconsistent. Manager review required.'))

    def action_gt_assign_pickup(self):
        self.ensure_one()
        self.check_access('read')
        location = self._gt_location()
        if not location or not self.gt_pickup_exception:
            raise ValidationError(self.env._('A configured pickup location and scheduling exception are required.'))
        self.env['gt.pickup.booking']._authorize(location)
        return {'type': 'ir.actions.act_window', 'res_model': 'gt.pickup.order.assign',
                'name': self.env._('Assign pickup time'), 'view_mode': 'form', 'target': 'new',
                'context': {'default_sale_order_id': self.id}}

    def _gt_manager_assign(self, destination, reason):
        self.ensure_one()
        self.check_access('read')
        location = self._gt_location()
        if not location:
            raise ValidationError(self.env._('Configure the pickup location before assigning a time.'))
        service = self.env['gt.pickup.booking']
        service._authorize(location)
        reason = safe_reason(reason)
        if not reason or self.state != 'sale' or not self.gt_pickup_exception or destination.location_id != location:
            raise ValidationError(self.env._('Choose a slot at this pickup location and give a resolution reason.'))
        service._order_lock(self)
        original = self._gt_bookings()[:1].with_env(self.env)
        if original and original.state not in ('cancelled',):
            return original._manager_assign(destination, reason)
        replacement = service._hold(self, destination)
        replacement._confirm()
        if original.exception:
            original._resolve_exception(reason)
        self._gt_metadata({'gt_pickup_exception': False, 'gt_pickup_exception_reason': False})
        replacement._event('manager_resolution', 'booked', 'booked', reason=reason)
        activity_type = self.env.ref('mail.mail_activity_data_todo')
        self.sudo().activity_ids.filtered(lambda a: a.activity_type_id == activity_type and a.summary == self.env._('Review pickup scheduling')).action_done()
        return replacement


class Booking(models.Model):
    _inherit = 'gt.pickup.booking'

    def _manager_assign(self, destination, reason):
        self.ensure_one()
        self._authorize(self.location_id)
        reason = safe_reason(reason)
        if not reason:
            raise ValidationError(self.env._('A resolution reason is required.'))
        if self.sale_order_id.state != 'sale' or not (self.exception or self.sale_order_id.gt_pickup_exception):
            raise ValidationError(self.env._('A committed order with a scheduling exception is required.'))
        self._locked(destination)
        if self.state == 'booked':
            self._reschedule(destination, reason=reason)
            replacement = self
        elif self.state in ('held', 'expired'):
            if self.state == 'held' and self.hold_expiry > fields.Datetime.now():
                self._release('Manager assigning replacement for scheduling exception')
            replacement = self.env['gt.pickup.booking']._hold(self.sale_order_id, destination)
            replacement._confirm()
        else:
            raise ValidationError(self.env._('This reservation cannot be assigned an alternative time.'))
        if self.exception:
            self._resolve_exception(reason)
        self.sale_order_id._gt_metadata({'gt_pickup_exception': False, 'gt_pickup_exception_reason': False})
        replacement._event('manager_resolution', replacement.state, replacement.state, old_slot=self.slot_id, reason=reason)
        activity_type = self.env.ref('mail.mail_activity_data_todo')
        activities = self.sale_order_id.sudo().activity_ids.filtered(lambda a: a.activity_type_id == activity_type and a.summary == self.env._('Review pickup scheduling'))
        activities.action_done()
        return replacement


class Transaction(models.Model):
    _inherit = 'payment.transaction'

    def _post_process(self):
        # Native delivery's pending pay-on-delivery confirmation and sale's
        # amount/signature checks remain authoritative. Failed txs have no booking side effects.
        return super(Transaction, self.with_context(_gt_payment_commit=_PAYMENT_COMMIT))._post_process()

    def _check_amount_and_confirm_order(self):
        return super(Transaction, self.with_context(_gt_payment_commit=_PAYMENT_COMMIT))._check_amount_and_confirm_order()


class Move(models.Model):
    _inherit = 'stock.move'

    def _action_done(self, cancel_backorder=False):
        # Protect final outbound moves, including direct move completion. Internal
        # preparation, inbound returns and unrelated deliveries are untouched.
        self.filtered(lambda m: m.state not in ('done', 'cancel') and m.location_dest_id.usage == 'customer'
                      and m.location_id.usage != 'customer' and m.sale_line_id).sale_line_id.order_id._gt_handover_guard()
        return super()._action_done(cancel_backorder=cancel_backorder)
