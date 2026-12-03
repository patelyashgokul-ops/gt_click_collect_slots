"""Transactional pickup services; native sales, payment and stock stay authoritative."""
from datetime import datetime, time, timedelta
import pytz
from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from .utils import safe_reason

COMMITTED = ('booked', 'preparing', 'ready', 'collected', 'no_show')
LIVE = ('held', *COMMITTED)


class SaleOrder(models.Model):
    _inherit = 'sale.order'
    gt_pickup_revision = fields.Integer(readonly=True, copy=False)

    def write(self, vals):
        identity = {'company_id', 'warehouse_id', 'carrier_id', 'partner_id', 'partner_shipping_id', 'website_id'}
        if identity.intersection(vals):
            for order in self.sorted('id'):
                changed = any(key in vals and vals[key] != order[key].id for key in identity)
                if changed and order._gt_is_identity_refresh():
                    continue
                if changed and order.website_id and order.state in ('draft', 'sent'):
                    holds = self.env['gt.pickup.booking'].sudo().search([
                        ('sale_order_id', '=', order.id), ('state', '=', 'held'),
                    ])
                    for hold in holds:
                        hold._release('Native cart identity changed')
                    if holds and not order.gt_pickup_exception:
                        order._gt_metadata({'gt_pickup_managed': False})
                if changed and self.env['gt.pickup.booking'].sudo().search_count([
                    ('sale_order_id', '=', order.id), '|', ('state', 'in', COMMITTED),
                    '&', ('state', '=', 'held'), ('hold_expiry', '>', fields.Datetime.now()),
                ]):
                    raise ValidationError('Cancel the pickup reservation before changing the order pickup identity.')
        return super().write(vals)


class Slot(models.Model):
    _name = 'gt.pickup.slot'
    _description = 'Dated pickup capacity'
    _check_company_auto = True
    _order = 'start_datetime, id'
    _rec_name = 'display_interval'

    location_id = fields.Many2one('gt.pickup.location', required=True, ondelete='restrict', check_company=True, index=True)
    company_id = fields.Many2one(related='location_id.company_id', store=True)
    warehouse_id = fields.Many2one(related='location_id.warehouse_id')
    start_datetime = fields.Datetime(required=True, index=True)
    end_datetime = fields.Datetime(required=True)
    local_date = fields.Date(required=True, index=True)
    display_interval = fields.Char(compute='_compute_display_interval', store=True)
    capacity = fields.Integer(required=True)
    active = fields.Boolean(default=True)
    held_count = fields.Integer(compute='_compute_counts')
    committed_count = fields.Integer(compute='_compute_counts')
    available_capacity = fields.Integer(compute='_compute_counts')
    utilization = fields.Float(compute='_compute_counts')
    revision = fields.Integer(readonly=True)
    booking_ids = fields.One2many('gt.pickup.booking', 'slot_id')
    _identity = models.Constraint('UNIQUE(location_id, start_datetime, end_datetime)', 'Duplicate slot.')
    _positive = models.Constraint('CHECK(capacity > 0 AND end_datetime > start_datetime)', 'Slots need positive capacity and duration.')

    @api.depends('start_datetime', 'end_datetime', 'location_id.timezone')
    def _compute_display_interval(self):
        for slot in self:
            if not slot.start_datetime or not slot.end_datetime:
                slot.display_interval = False
                continue
            tz = pytz.timezone(slot.location_id.timezone)
            start = pytz.UTC.localize(slot.start_datetime).astimezone(tz)
            end = pytz.UTC.localize(slot.end_datetime).astimezone(tz)
            finish = end.strftime('%H:%M' if start.date() == end.date() else '%Y-%m-%d %H:%M')
            slot.display_interval = f'{start:%Y-%m-%d %H:%M} - {finish} ({slot.location_id.timezone})'

    def _usage(self):
        if not self:
            return {}
        self.env['gt.pickup.booking'].flush_model(['slot_id', 'state', 'hold_expiry'])
        self.env.cr.execute('''
            SELECT slot_id,
                   count(*) FILTER (WHERE state='held' AND hold_expiry > %s),
                   count(*) FILTER (WHERE state IN %s)
              FROM gt_pickup_booking WHERE slot_id = ANY(%s) GROUP BY slot_id
        ''', [fields.Datetime.now(), COMMITTED, self.ids])
        return {slot_id: (held, committed) for slot_id, held, committed in self.env.cr.fetchall()}

    def _counts(self):
        self.invalidate_recordset(['held_count', 'committed_count', 'available_capacity', 'utilization'])
        self.mapped('available_capacity')

    @api.depends('booking_ids.state', 'booking_ids.hold_expiry', 'capacity', 'active')
    def _compute_counts(self):
        usage = self._usage()
        for slot in self:
            held, committed = usage.get(slot.id, (0, 0))
            slot.held_count = held
            slot.committed_count = committed
            slot.available_capacity = max(0, slot.capacity-held-committed) if slot.active else 0
            slot.utilization = 100*(held+committed)/slot.capacity if slot.capacity else 0

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError('Slots can only be generated by the scheduling service.')

    def write(self, vals):
        raise AccessError('Slots are protected. Change scheduling policy instead.')

    def unlink(self):
        raise AccessError('Historical slots cannot be deleted.')

    def _lock(self):
        self.flush_recordset()
        if self:
            self.env.cr.execute('SELECT id FROM gt_pickup_slot WHERE id=ANY(%s) ORDER BY id FOR UPDATE', [self.ids])
            self.env.cr.execute('UPDATE gt_pickup_slot SET revision=COALESCE(revision,0)+1 WHERE id=ANY(%s)', [self.ids])
        self.invalidate_recordset()

    @api.model
    def _windows(self, location, day=None):
        """Pure local calendar. Skip DST gaps, folds and offset-changing intervals."""
        tz = pytz.timezone(location.timezone)
        today = pytz.UTC.localize(fields.Datetime.now()).astimezone(tz).date()
        schedules = location.schedule_ids.filtered('active')
        closures = location.closure_ids.filtered('active')
        result = {}
        if not location.active:
            return result
        if day is not None and not today <= day <= today+timedelta(days=location.horizon_days):
            return result
        days = [day] if day is not None else [today+timedelta(days=offset) for offset in range(location.horizon_days+1)]
        for day in days:
            day_closures = closures.filtered(lambda c: c.date_from <= day <= c.date_to)
            for schedule in schedules.filtered(lambda s: s.weekday == str(day.weekday())):
                for minute in range(schedule.opening_minute, schedule.closing_minute-location.slot_minutes+1, location.slot_minutes):
                    finish = minute+location.slot_minutes
                    if any(not c.partial or minute < c.closing_minute and finish > c.opening_minute for c in day_closures):
                        continue
                    try:
                        start = tz.localize(datetime.combine(day, time())+timedelta(minutes=minute), is_dst=None).astimezone(pytz.UTC).replace(tzinfo=None)
                        end = tz.localize(datetime.combine(day, time())+timedelta(minutes=finish), is_dst=None).astimezone(pytz.UTC).replace(tzinfo=None)
                    except (pytz.NonExistentTimeError, pytz.AmbiguousTimeError):
                        continue
                    if end-start == timedelta(minutes=location.slot_minutes):
                        result[(start, end)] = (day, schedule.capacity_override or location.capacity)
        return result

    @api.model
    def _reconcile(self, location, generate=False, max_new=1000):
        """Caller holds the location mutex. Never rewrite an absolute interval or delete history."""
        now = fields.Datetime.now()
        windows = self._windows(location)
        existing = self.sudo().with_context(active_test=False).search([('location_id', '=', location.id), ('end_datetime', '>', now)])
        existing._lock()
        usage = existing._usage()
        identity = {(s.start_datetime, s.end_datetime): s for s in existing}
        for slot in existing:
            expected = windows.get((slot.start_datetime, slot.end_datetime))
            used = sum(usage.get(slot.id, (0, 0)))
            if slot.start_datetime <= now:
                continue
            if used and (not expected or expected[1] < used):
                raise ValidationError('Configuration would invalidate reserved capacity. Reschedule or cancel affected reservations first.')
            vals = {}
            if not expected:
                if slot.active:
                    vals['active'] = False
            else:
                if slot.capacity != expected[1]:
                    vals['capacity'] = expected[1]
                if not slot.active:
                    vals['active'] = True
            if vals:
                super(Slot, slot).write(vals)
        if generate:
            values = []
            for (start, end), (day, capacity) in sorted(windows.items()):
                if start < now+timedelta(minutes=location.preparation_minutes):
                    continue
                if (start, end) not in identity:
                    values.append({'location_id': location.id, 'start_datetime': start, 'end_datetime': end, 'local_date': day, 'capacity': capacity})
                    if len(values) == max_new:
                        break
            if values:
                super(Slot, self.sudo()).create(values)
        return self.search([('location_id', '=', location.id), ('start_datetime', '>=', now+timedelta(minutes=location.preparation_minutes))])

    @api.model
    def _generate(self, location):
        self.env['gt.pickup.booking']._authorize(location)
        location._lock()
        return self._reconcile(location, generate=True)

    @api.model
    def _cron_generate(self, batch_size=5):
        if not self.env.su:
            raise AccessError('Scheduled generation requires the system service.')
        companies = self.env['res.company'].sudo().search([])
        locations = self.env['gt.pickup.location'].with_context(allowed_company_ids=companies.ids).search([], order='generated_at, id', limit=min(max(batch_size, 1), 50))
        for location in locations:
            scoped = location.with_company(location.company_id)
            self.with_company(location.company_id)._generate(scoped)
            scoped._mark_generated()

    @api.model
    def _available(self, order, location, limit=2000, result_limit=2000):
        self.env['gt.pickup.booking']._authorize(location)
        order.check_access('read')
        now = fields.Datetime.now()
        candidates = self.search([('location_id', '=', location.id), ('start_datetime', '>=', now+timedelta(minutes=location.preparation_minutes))], limit=min(max(limit, 1), 2000))
        candidates._counts()
        result = self.browse()
        for slot in candidates:
            if not slot.available_capacity:
                continue
            try:
                self.env['gt.pickup.booking']._validate(order, slot)
            except ValidationError:
                continue
            if slot.available_capacity:
                result |= slot
                if len(result) >= min(max(result_limit, 1), 2000):
                    break
        return result


class Booking(models.Model):
    _name = 'gt.pickup.booking'
    _description = 'Pickup reservation'
    _check_company_auto = True
    _order = 'id desc'

    name = fields.Char(required=True, readonly=True, copy=False)
    location_id = fields.Many2one('gt.pickup.location', required=True, ondelete='restrict', check_company=True, index=True)
    company_id = fields.Many2one(related='location_id.company_id', store=True)
    slot_id = fields.Many2one('gt.pickup.slot', required=True, ondelete='restrict', check_company=True, index=True)
    sale_order_id = fields.Many2one('sale.order', required=True, ondelete='restrict', check_company=True, index=True)
    partner_id = fields.Many2one(related='sale_order_id.partner_id')
    website_id = fields.Many2one(related='sale_order_id.website_id')
    warehouse_id = fields.Many2one(related='location_id.warehouse_id')
    start_datetime = fields.Datetime(related='slot_id.start_datetime')
    end_datetime = fields.Datetime(related='slot_id.end_datetime')
    local_pickup_time = fields.Char(related='slot_id.display_interval')
    state = fields.Selection([(s, s.replace('_', ' ').title()) for s in ('held', *COMMITTED, 'cancelled', 'expired')], required=True, readonly=True, index=True)
    hold_expiry = fields.Datetime(readonly=True, index=True)
    hold_started = fields.Datetime(readonly=True)
    booked_datetime = fields.Datetime(readonly=True)
    assigned_user_id = fields.Many2one('res.users', readonly=True)
    preparation_datetime = fields.Datetime(readonly=True)
    ready_datetime = fields.Datetime(readonly=True)
    collected_datetime = fields.Datetime(readonly=True)
    cancelled_datetime = fields.Datetime(readonly=True)
    cancellation_reason = fields.Char(readonly=True)
    exception = fields.Boolean(readonly=True)
    exception_reason = fields.Text(readonly=True)
    overdue = fields.Boolean(compute='_overdue')
    event_ids = fields.One2many('gt.pickup.event', 'booking_id', readonly=True)
    _reference = models.Constraint('UNIQUE(name)', 'Booking reference must be unique.')

    def init(self):
        self.env.cr.execute("CREATE UNIQUE INDEX IF NOT EXISTS gt_pickup_booking_order_unique ON gt_pickup_booking(sale_order_id) WHERE state NOT IN ('cancelled','expired')")
        self.env.cr.execute("CREATE INDEX IF NOT EXISTS gt_pickup_live_hold_expiry ON gt_pickup_booking(hold_expiry,id) WHERE state='held'")

    @api.depends('state', 'slot_id.end_datetime', 'location_id.grace_minutes')
    def _overdue(self):
        for booking in self:
            booking.overdue = booking.state in ('booked', 'preparing', 'ready') and fields.Datetime.now() > booking.end_datetime+timedelta(minutes=booking.location_id.grace_minutes)

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError('Use the internal reservation service.')

    def write(self, vals):
        raise AccessError('Reservations must use validated transitions.')

    def unlink(self):
        raise AccessError('Booking history cannot be deleted.')

    def _authorize(self, location):
        location.ensure_one()
        if not location.exists() or location.company_id not in self.env.companies:
            raise AccessError('Pickup location is outside the active companies.')
        if not self.env.su:
            if not self.env.user.has_group('gt_click_collect_slots.group_manager'):
                raise AccessError('Pickup manager access required.')
            location.check_access('read')

    def _order_lock(self, order):
        order.ensure_one()
        if not order.exists():
            raise ValidationError('Sales order does not exist.')
        order.check_access('read')
        order.flush_recordset()
        self.env.cr.execute('UPDATE sale_order SET gt_pickup_revision=COALESCE(gt_pickup_revision,0)+1 WHERE id=%s', [order.id])
        order.invalidate_recordset()

    def _validate(self, order, slot, confirmation=False):
        order.ensure_one()
        slot.ensure_one()
        if not slot.exists() or not order.exists():
            raise ValidationError('Order or slot no longer exists.')
        location = slot.location_id
        if slot.company_id != order.company_id or order.company_id != location.company_id or order.warehouse_id != location.warehouse_id:
            raise ValidationError('Order company or warehouse does not match the slot.')
        carrier = order.carrier_id
        if not carrier.active or not location.warehouse_id.active or carrier.delivery_type != 'in_store' or order.warehouse_id not in carrier.warehouse_ids or carrier.company_id and carrier.company_id != order.company_id:
            raise ValidationError('An eligible native pickup order is required.')
        if (order.partner_shipping_id.pickup_location_data or {}).get('id') != location.warehouse_id.id:
            raise ValidationError('Native pickup selection does not match.')
        if order.partner_shipping_id.pickup_delivery_method_id != carrier:
            raise ValidationError('Native pickup carrier does not match the shipping selection.')
        if order.state not in (('sale',) if confirmation else ('draft', 'sent', 'sale')):
            raise ValidationError('Order state is not eligible.')
        if order.website_id and order.website_id.company_id != location.company_id:
            raise ValidationError('Website company does not match the policy.')
        if location.website_ids and order.website_id not in location.website_ids:
            raise ValidationError('Website is outside policy applicability.')
        if carrier.website_id and order.website_id and carrier.website_id != order.website_id:
            raise ValidationError('Carrier is outside website applicability.')
        now = fields.Datetime.now()
        if not location.active or not slot.active or slot.start_datetime < now+timedelta(minutes=location.preparation_minutes):
            raise ValidationError('Slot is no longer available within preparation time.')
        day = pytz.UTC.localize(slot.start_datetime).astimezone(pytz.timezone(location.timezone)).date()
        if (slot.start_datetime, slot.end_datetime) not in self.env['gt.pickup.slot']._windows(location, day=day):
            raise ValidationError('Slot is outside the current horizon, working hours or closure policy.')

    def _locked(self, destination=None):
        self.ensure_one()
        self.check_access('read')
        self._authorize(self.location_id)
        self._order_lock(self.sale_order_id)
        self.location_id._lock()
        self.env.cr.execute('SELECT id FROM gt_pickup_booking WHERE id=%s FOR UPDATE', [self.id])
        self.invalidate_recordset()
        slots = self.slot_id
        if destination is not None:
            destination.ensure_one()
            if destination.location_id != self.location_id:
                raise ValidationError('Rescheduling must retain the warehouse policy.')
            slots |= destination
        slots._lock()

    @api.model
    def _hold(self, order, slot):
        slot.ensure_one()
        self._authorize(slot.location_id)
        self._order_lock(order)
        slot.location_id._lock()
        existing = self.sudo().search([('sale_order_id', '=', order.id), ('state', 'in', LIVE)], limit=1)
        (slot | existing.slot_id)._lock()
        self._validate(order, slot)
        if existing:
            existing.invalidate_recordset()
            if existing.state == 'held' and existing.hold_expiry <= fields.Datetime.now():
                existing._expire_locked()
            elif existing.slot_id == slot and existing.state in ('held', 'booked'):
                return existing.with_env(self.env)
            else:
                raise ValidationError('Order already has a reservation.')
        slot._counts()
        if not slot.available_capacity:
            raise ValidationError('Pickup slot is full.')
        now = fields.Datetime.now()
        # One explicit shared sequence keeps references unique across companies.
        reference = self.env.ref('gt_click_collect_slots.sequence_booking').sudo()._next()
        booking = super(Booking, self.sudo()).create({'name': reference, 'location_id': slot.location_id.id, 'slot_id': slot.id, 'sale_order_id': order.id, 'state': 'held', 'hold_started': now, 'hold_expiry': min(slot.start_datetime, now+timedelta(minutes=slot.location_id.hold_minutes))})
        booking._event('hold_created', '', 'held')
        return booking.with_env(self.env)

    def _event(self, kind, previous, new, old_slot=None, reason=None):
        self.env['gt.pickup.event']._append({'company_id': self.company_id.id, 'location_id': self.location_id.id, 'booking_id': self.id, 'event_type': kind, 'previous_state': previous, 'new_state': new, 'previous_slot_id': (old_slot or self.slot_id).id, 'new_slot_id': self.slot_id.id, 'details': safe_reason(reason)})

    def _confirm(self):
        self._locked()
        if self.state == 'booked':
            return self
        if self.state != 'held' or self.hold_expiry <= fields.Datetime.now():
            raise ValidationError('Only a live hold can be confirmed.')
        self._validate(self.sale_order_id, self.slot_id, confirmation=True)
        self.slot_id._counts()
        if self.slot_id.held_count+self.slot_id.committed_count > self.slot_id.capacity:
            raise ValidationError('Capacity invariant violated.')
        super(Booking, self.sudo()).write({'state': 'booked', 'booked_datetime': fields.Datetime.now()})
        self._event('confirmed', 'held', 'booked')
        return self

    def _cancel(self, reason):
        self._locked()
        if self.state == 'cancelled':
            return self
        reason = safe_reason(reason)
        if self.state not in ('held', 'booked') or not reason:
            raise ValidationError('A reason and eligible booking are required.')
        previous = self.state
        super(Booking, self.sudo()).write({'state': 'cancelled', 'cancelled_datetime': fields.Datetime.now(), 'cancellation_reason': reason})
        self._event('cancelled', previous, 'cancelled', reason=reason)
        return self

    def _reschedule(self, destination, reason=None):
        self._locked(destination)
        now = fields.Datetime.now()
        if self.state not in ('held', 'booked') or self.state == 'held' and self.hold_expiry <= now:
            raise ValidationError('Reservation cannot be rescheduled.')
        self._validate(self.sale_order_id, destination, confirmation=self.state == 'booked')
        if self.slot_id == destination:
            return self
        if now >= self.slot_id.start_datetime-timedelta(minutes=self.location_id.cutoff_minutes):
            raise ValidationError('Rescheduling cutoff has passed.')
        destination._counts()
        if not destination.available_capacity:
            raise ValidationError('Destination is full.')
        previous = self.slot_id
        super(Booking, self.sudo()).write({'slot_id': destination.id})
        self._event('rescheduled', self.state, self.state, old_slot=previous, reason=reason)
        return self

    def _extend_hold(self):
        self._locked()
        now = fields.Datetime.now()
        if self.state != 'held' or self.hold_expiry <= now:
            raise ValidationError('Only live holds may be extended.')
        self._validate(self.sale_order_id, self.slot_id)
        expiry = min(self.slot_id.start_datetime, now+timedelta(minutes=self.location_id.hold_minutes), self.hold_started+timedelta(minutes=60))
        if expiry > self.hold_expiry:
            super(Booking, self.sudo()).write({'hold_expiry': expiry})
            self._event('hold_extended', 'held', 'held')
        return self

    def _release(self, reason):
        self._locked()
        if self.state == 'cancelled':
            return self
        if self.state != 'held':
            raise ValidationError('Only holds may be released.')
        return self._cancel(reason)

    def _revalidate(self):
        self._locked()
        if self.state not in ('held', 'booked'):
            raise ValidationError('Only active reservations can be revalidated in this phase.')
        self._validate(self.sale_order_id, self.slot_id, confirmation=self.state == 'booked')
        if self.state == 'held' and self.hold_expiry <= fields.Datetime.now():
            raise ValidationError('Hold has expired.')
        self.slot_id._counts()
        if self.slot_id.held_count+self.slot_id.committed_count > self.slot_id.capacity:
            raise ValidationError('Capacity invariant violated.')
        return True

    def _flag_exception(self, reason):
        self._locked()
        reason = safe_reason(reason)
        if not reason:
            raise ValidationError('An exception reason is required.')
        if not self.exception or self.exception_reason != reason:
            super(Booking, self.sudo()).write({'exception': True, 'exception_reason': reason})
            self._event('exception', self.state, self.state, reason=reason)

    def _resolve_exception(self, reason):
        self._locked()
        if not self.exception:
            return
        reason = safe_reason(reason)
        if not reason:
            raise ValidationError('A resolution reason is required.')
        if self.state in ('held', 'booked'):
            self._revalidate()
        elif self.sale_order_id.state != 'cancel':
            replacement = self.sudo().search([
                ('sale_order_id', '=', self.sale_order_id.id), ('id', '!=', self.id),
                ('location_id', '=', self.location_id.id), ('state', '=', 'booked'),
                ('exception', '=', False),
            ], limit=1)
            if not replacement:
                raise ValidationError('Confirm a replacement reservation at this pickup location or use standard order cancellation before resolving this exception.')
            replacement.with_env(self.env)._revalidate()
            reason = safe_reason(f'Replacement {replacement.name}: {reason}')
        super(Booking, self.sudo()).write({'exception': False, 'exception_reason': False})
        self._event('exception_resolved', self.state, self.state, reason=reason)

    def _expire_locked(self):
        if self.state == 'held' and self.hold_expiry <= fields.Datetime.now():
            super(Booking, self.sudo()).write({'state': 'expired'})
            self._event('expired', 'held', 'expired')

    @api.model
    def _cron_expire(self, batch_size=200):
        if not self.env.su:
            raise AccessError('Scheduled expiry requires the system service.')
        companies = self.env['res.company'].sudo().search([])
        bookings = self.with_context(allowed_company_ids=companies.ids).search([('state', '=', 'held'), ('hold_expiry', '<=', fields.Datetime.now())], limit=min(max(batch_size, 1), 1000), order='hold_expiry,id')
        for booking in bookings:
            scoped = booking.with_company(booking.company_id)
            scoped._locked()
            scoped._expire_locked()

    def action_manage(self):
        self.ensure_one()
        self.check_access('read')
        self._authorize(self.location_id)
        return {'type': 'ir.actions.act_window', 'name': 'Manage pickup reservation', 'res_model': 'gt.pickup.manage', 'view_mode': 'form', 'target': 'new', 'context': {'default_booking_id': self.id}}

    def action_audit(self):
        self.check_access('read')
        return {'type': 'ir.actions.act_window', 'name': 'Booking history', 'res_model': 'gt.pickup.event', 'view_mode': 'list,form', 'domain': [('booking_id', 'in', self.ids)]}


class Event(models.Model):
    _name = 'gt.pickup.event'
    _description = 'Append-only pickup audit event'
    _order = 'id desc'

    company_id = fields.Many2one('res.company', required=True, ondelete='restrict')
    booking_id = fields.Many2one('gt.pickup.booking', ondelete='restrict', index=True)
    location_id = fields.Many2one('gt.pickup.location', ondelete='restrict', index=True)
    event_type = fields.Char(required=True)
    actor_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    timestamp = fields.Datetime(required=True)
    previous_state = fields.Char()
    new_state = fields.Char()
    previous_slot_id = fields.Many2one('gt.pickup.slot', ondelete='restrict')
    new_slot_id = fields.Many2one('gt.pickup.slot', ondelete='restrict')
    details = fields.Text()

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError('Audit events require the internal append service.')

    @api.model
    def _append(self, vals):
        location = self.env['gt.pickup.location'].sudo().browse(vals.get('location_id')).exists()
        if not location or vals.get('company_id') != location.company_id.id:
            raise ValidationError('Audit event must belong to its location company.')
        booking = self.env['gt.pickup.booking'].sudo().browse(vals.get('booking_id')).exists()
        if booking and booking.location_id != location:
            raise ValidationError('Audit event booking and location must match.')
        values = dict(vals, details=safe_reason(vals.get('details')), actor_id=self.env.uid, timestamp=fields.Datetime.now())
        return super(Event, self.sudo()).create(values)

    def write(self, vals):
        raise AccessError('Audit events are immutable.')

    def unlink(self):
        raise AccessError('Audit events are immutable.')
