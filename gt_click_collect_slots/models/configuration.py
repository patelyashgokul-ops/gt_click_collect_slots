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
    revision = fields.Integer(default=0, readonly=True, copy=False)
    generated_at = fields.Datetime(default='1970-01-01 00:00:00', readonly=True, copy=False)
    slot_count = fields.Integer(compute='_compute_counts')
    booking_count = fields.Integer(compute='_compute_counts')
    event_ids = fields.One2many('gt.pickup.event', 'location_id', readonly=True)

    def init(self):
        self.env.cr.execute('CREATE UNIQUE INDEX IF NOT EXISTS gt_pickup_policy_active_unique ON gt_pickup_location(company_id, warehouse_id) WHERE active')

    def _lock(self):
        # UPDATE deliberately creates a new row version under REPEATABLE READ.
        self.flush_recordset()
        for location in self.sorted('id'):
            self.env.cr.execute('UPDATE gt_pickup_location SET revision=revision+1 WHERE id=%s', [location.id])
        self.invalidate_recordset()

    def _mark_generated(self):
        super(Location, self.sudo()).write({'generated_at': fields.Datetime.now()})

    def _compute_counts(self):
        for location in self:
            location.slot_count = self.env['gt.pickup.slot'].search_count([('location_id', '=', location.id)])
            location.booking_count = self.env['gt.pickup.booking'].search_count([('location_id', '=', location.id)])

    def action_slots(self):
        self.check_access('read')
        return {'type': 'ir.actions.act_window', 'name': 'Pickup slots', 'res_model': 'gt.pickup.slot', 'view_mode': 'list,calendar,form', 'domain': [('location_id', 'in', self.ids)]}

    def action_bookings(self):
        self.check_access('read')
        return {'type': 'ir.actions.act_window', 'name': 'Pickup reservations', 'res_model': 'gt.pickup.booking', 'view_mode': 'list,form', 'domain': [('location_id', 'in', self.ids)]}

    def _audit_configuration(self, kind):
        for r in self:
            self.env['gt.pickup.event']._append({'company_id': r.company_id.id, 'location_id': r.id, 'event_type': kind})

    @api.model_create_multi
    def create(self, vals_list):
        if any('revision' in vals or 'generated_at' in vals for vals in vals_list):
            raise AccessError('Scheduling service metadata cannot be supplied manually.')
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
        self.check_access('write')
        if {'revision', 'generated_at'}.intersection(vals):
            raise AccessError('Scheduling service metadata cannot be supplied manually.')
        with self.env.cr.savepoint():
            self._lock()
            identity = {'warehouse_id', 'company_id', 'timezone', 'website_ids'}
            changed_identity = any(key in vals and (key == 'website_ids' or vals[key] != (r[key].id if key in ('warehouse_id', 'company_id') else r[key])) for r in self for key in identity)
            if changed_identity and self.env['gt.pickup.booking'].sudo().search_count([('location_id', 'in', self.ids)]):
                raise ValidationError('Policy has booking history; warehouse, company, timezone and website identity are protected.')
            result = super().write(vals)
            for location in self:
                self.env['gt.pickup.slot']._reconcile(location)
                self.env['gt.pickup.event']._append({'company_id': location.company_id.id, 'location_id': location.id, 'event_type': 'configuration_changed', 'details': ', '.join(sorted(vals))})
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
        with self.env.cr.savepoint():
            locations = self.env['gt.pickup.location'].browse(sorted({v['location_id'] for v in vals_list}))
            locations._lock()
            records = super().create(vals_list)
            for location in locations:
                self.env['gt.pickup.slot']._reconcile(location)
            locations._audit_configuration('schedule_created')
            return records

    def write(self, vals):
        self.check_access('write')
        with self.env.cr.savepoint():
            locations = self.location_id | self.env['gt.pickup.location'].browse(vals.get('location_id', []))
            locations._lock()
            result = super().write(vals)
            for location in locations:
                self.env['gt.pickup.slot']._reconcile(location)
            locations._audit_configuration('schedule_changed')
            return result

    def unlink(self):
        raise AccessError('Archive opening intervals to preserve configuration history.')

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
        with self.env.cr.savepoint():
            locations = self.env['gt.pickup.location'].browse(sorted({v['location_id'] for v in vals_list}))
            locations._lock()
            records = super().create(vals_list)
            for location in locations:
                self.env['gt.pickup.slot']._reconcile(location)
            locations._audit_configuration('closure_created')
            return records

    def write(self, vals):
        self.check_access('write')
        with self.env.cr.savepoint():
            locations = self.location_id | self.env['gt.pickup.location'].browse(vals.get('location_id', []))
            locations._lock()
            result = super().write(vals)
            for location in locations:
                self.env['gt.pickup.slot']._reconcile(location)
            locations._audit_configuration('closure_changed')
            return result

    def unlink(self):
        raise AccessError('Archive closures to preserve configuration history.')
