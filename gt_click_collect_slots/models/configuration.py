from datetime import datetime, time, timedelta

import pytz

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError


class Warehouse(models.Model):
    _inherit = 'stock.warehouse'

    pickup_policy_ids = fields.One2many('gt.pickup.location', 'warehouse_id', string='Pickup scheduling policies', groups='gt_click_collect_slots.group_manager')


class Location(models.Model):
    _name = 'gt.pickup.location'
    _description = 'Warehouse pickup scheduling policy'
    _check_company_auto = True

    name = fields.Char(required=True)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company)
    warehouse_id = fields.Many2one('stock.warehouse', required=True, check_company=True, ondelete='restrict')
    website_ids = fields.Many2many('website', check_company=True)
    timezone = fields.Selection([(x, x) for x in pytz.all_timezones], required=True, default='UTC')
    instructions = fields.Text()
    slot_minutes = fields.Integer(required=True, default=30)
    capacity = fields.Integer(required=True, default=5)
    preparation_minutes = fields.Integer(default=60)
    horizon_days = fields.Integer(default=30)
    hold_minutes = fields.Integer(default=10)
    cutoff_minutes = fields.Integer(default=60)
    grace_minutes = fields.Integer(default=30)
    operator_ids = fields.Many2many('res.users', string='Allowed pickup operators')
    manager_id = fields.Many2one('res.users', string='Responsible pickup manager')
    schedule_ids = fields.One2many('gt.pickup.schedule', 'location_id')
    closure_ids = fields.One2many('gt.pickup.closure', 'location_id')
    revision = fields.Integer(default=0, readonly=True)

    def init(self):
        self.env.cr.execute('CREATE UNIQUE INDEX IF NOT EXISTS gt_pickup_policy_active_unique ON gt_pickup_location(company_id, warehouse_id) WHERE active')

    def _lock(self):
        # UPDATE deliberately creates a new row version under REPEATABLE READ.
        for location in self.sorted('id'):
            self.env.cr.execute('UPDATE gt_pickup_location SET revision=revision+1 WHERE id=%s', [location.id])
        self.invalidate_recordset()

    def _audit_configuration(self, kind):
        for r in self:
            self.env['gt.pickup.event']._append({'company_id': r.company_id.id, 'location_id': r.id, 'event_type': kind})

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        records._audit_configuration('policy_created')
        return records

    @api.constrains('slot_minutes', 'capacity', 'preparation_minutes', 'horizon_days', 'hold_minutes', 'cutoff_minutes', 'grace_minutes', 'website_ids', 'company_id', 'warehouse_id')
    def _validate_policy(self):
        for r in self:
            if not 5 <= r.slot_minutes <= 240 or 1440 % r.slot_minutes:
                raise ValidationError('Slot duration must divide a day and be between 5 and 240 minutes.')
            if r.capacity <= 0 or not 1 <= r.horizon_days <= 90 or not 1 <= r.hold_minutes <= 60:
                raise ValidationError('Capacity must be positive; horizon 1–90 days; hold lifetime 1–60 minutes.')
            if min(r.preparation_minutes, r.cutoff_minutes, r.grace_minutes) < 0:
                raise ValidationError('Preparation, cutoff and grace must be nonnegative.')
            if r.warehouse_id.company_id != r.company_id or any(w.company_id != r.company_id for w in r.website_ids):
                raise ValidationError('Warehouse and websites must belong to the policy company.')

    def write(self, vals):
        self._lock()
        protected = {'warehouse_id', 'company_id', 'timezone', 'slot_minutes', 'capacity', 'website_ids', 'active'}
        if protected.intersection(vals) and self.env['gt.pickup.booking'].sudo().search_count([('location_id', 'in', self.ids)]):
            raise ValidationError('Policy has booking history; protected scheduling fields cannot change.')
        result = super().write(vals)
        for r in self:
            self.env['gt.pickup.event']._append({'company_id': r.company_id.id, 'location_id': r.id, 'event_type': 'configuration_changed', 'details': ', '.join(sorted(vals))})
        return result

    def unlink(self):
        raise AccessError('Archive pickup policies to preserve history.')


class Schedule(models.Model):
    _name = 'gt.pickup.schedule'
    _description = 'Recurring pickup opening interval'
    _check_company_auto = True
    _order = 'location_id, weekday, opening_minute'

    location_id = fields.Many2one('gt.pickup.location', required=True, ondelete='restrict', check_company=True)
    company_id = fields.Many2one(related='location_id.company_id', store=True)
    weekday = fields.Selection([(str(n), label) for n, label in enumerate(['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'])], required=True)
    opening_minute = fields.Integer(required=True, default=540)
    closing_minute = fields.Integer(required=True, default=1020)
    capacity_override = fields.Integer(help='Zero uses the location capacity.')
    active = fields.Boolean(default=True)

    @api.model_create_multi
    def create(self, vals_list):
        self.env['gt.pickup.location'].browse(sorted({v['location_id'] for v in vals_list}))._lock()
        self._guard_bookings([v['location_id'] for v in vals_list])
        records = super().create(vals_list)
        records.location_id._audit_configuration('schedule_created')
        return records

    def _guard_bookings(self, location_ids):
        if self.env['gt.pickup.booking'].sudo().search_count([('location_id', 'in', location_ids), ('state', 'not in', ['cancelled', 'expired'])]):
            raise ValidationError('Review existing reservations before changing opening hours.')

    def write(self, vals):
        (self.location_id | self.env['gt.pickup.location'].browse(vals.get('location_id', [])))._lock()
        self._guard_bookings(self.location_id.ids + ([vals['location_id']] if vals.get('location_id') else []))
        result = super().write(vals)
        self.location_id._audit_configuration('schedule_changed')
        return result

    @api.constrains('location_id', 'weekday', 'opening_minute', 'closing_minute', 'capacity_override', 'active')
    def _validate_interval(self):
        for r in self:
            if not 0 <= r.opening_minute < r.closing_minute <= 1440 or r.capacity_override < 0:
                raise ValidationError('Use a positive same-day interval and nonnegative capacity override.')
            if r.active and self.search_count([('id', '!=', r.id), ('location_id', '=', r.location_id.id), ('weekday', '=', r.weekday), ('active', '=', True), ('opening_minute', '<', r.closing_minute), ('closing_minute', '>', r.opening_minute)]):
                raise ValidationError('Opening intervals cannot overlap.')


class Closure(models.Model):
    _name = 'gt.pickup.closure'
    _description = 'Pickup holiday or closure'
    _check_company_auto = True

    location_id = fields.Many2one('gt.pickup.location', required=True, ondelete='restrict', check_company=True)
    company_id = fields.Many2one(related='location_id.company_id', store=True)
    date_from = fields.Date(required=True)
    date_to = fields.Date(required=True)
    partial = fields.Boolean()
    opening_minute = fields.Integer(default=0)
    closing_minute = fields.Integer(default=1440)
    reason = fields.Char(required=True)
    active = fields.Boolean(default=True)

    @api.constrains('date_from', 'date_to', 'partial', 'opening_minute', 'closing_minute')
    def _validate_dates(self):
        for r in self:
            if r.date_to < r.date_from or (r.date_to-r.date_from).days > 366:
                raise ValidationError('Closure date range must be ordered and bounded to 367 days.')
            if r.partial and not 0 <= r.opening_minute < r.closing_minute <= 1440:
                raise ValidationError('Invalid partial-day closure interval.')

    @api.model_create_multi
    def create(self, vals_list):
        self.env['gt.pickup.location'].browse(sorted({v['location_id'] for v in vals_list}))._lock()
        self.env['gt.pickup.schedule']._guard_bookings([v['location_id'] for v in vals_list])
        records = super().create(vals_list)
        records.location_id._audit_configuration('closure_created')
        return records

    def write(self, vals):
        (self.location_id | self.env['gt.pickup.location'].browse(vals.get('location_id', [])))._lock()
        self.env['gt.pickup.schedule']._guard_bookings(self.location_id.ids + ([vals['location_id']] if vals.get('location_id') else []))
        result = super().write(vals)
        self.location_id._audit_configuration('closure_changed')
        return result
