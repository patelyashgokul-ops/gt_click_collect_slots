"""Store preparation. Native stock remains authoritative; no stock ledger here."""
from datetime import timedelta
import hashlib

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import SQL
from .utils import safe_reason


class Location(models.Model):
    _inherit = 'gt.pickup.location'

    allow_operator_claim = fields.Boolean(default=True)

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su and self.env.user.has_group('gt_click_collect_slots.group_manager'):
            vals_list = [dict({'manager_id': self.env.uid}, **vals) for vals in vals_list]
        return super().create(vals_list)


class Booking(models.Model):
    _inherit = 'gt.pickup.booking'

    def _order_to_sql(self, table, order, reverse=False):
        result = super()._order_to_sql(table, order, reverse)
        if self.env.context.get('pickup_preparation_queue') and not reverse:
            overdue = SQL("CASE WHEN %s IN ('booked','preparing') AND %s <= %s THEN 0 ELSE 1 END",
                table.state, table.preparation_deadline, fields.Datetime.now())
            return SQL('%s, %s', overdue, result)
        return result

    priority = fields.Selection([('0', 'Normal'), ('1', 'High'), ('2', 'Urgent')], default='0', readonly=True)
    assigned_at = fields.Datetime(readonly=True)
    assigned_by_id = fields.Many2one('res.users', readonly=True)
    prepared_by_id = fields.Many2one('res.users', readonly=True)
    preparation_completed_at = fields.Datetime(readonly=True)
    ready_by_id = fields.Many2one('res.users', readonly=True)
    first_ready_at = fields.Datetime(readonly=True)
    last_stock_check = fields.Datetime(readonly=True)
    preparation_deadline = fields.Datetime(compute='_compute_deadline', store=True, index=True)
    pickup_date = fields.Date(related='slot_id.local_date', store=True, index=True)
    queue_time = fields.Datetime(string='Queue pickup time', related='slot_id.start_datetime', store=True, index=True)
    operational_notes = fields.Text(readonly=True)
    preparation_issue = fields.Text(readonly=True)
    timing_issue = fields.Char(readonly=True)
    exception_type = fields.Char(compute='_compute_exception_display')
    exception_severity = fields.Selection([('warning', 'Warning'), ('high', 'High'), ('critical', 'Critical')],
        compute='_compute_exception_display')
    exception_status = fields.Selection([('open', 'Needs resolution'), ('clear', 'No active issue')],
        compute='_compute_exception_display')
    issue_since = fields.Datetime(readonly=True)
    operations_checked_at = fields.Datetime(default='1970-01-01', readonly=True, index=True)
    no_show_at = fields.Datetime(readonly=True)
    no_show_by_id = fields.Many2one('res.users', readonly=True)
    no_show_reason = fields.Char(readonly=True)
    checklist_ids = fields.One2many('gt.pickup.check', 'booking_id', readonly=True)
    preparation_picking_ids = fields.Many2many('stock.picking', compute='_compute_readiness')
    handover_picking_ids = fields.Many2many('stock.picking', compute='_compute_readiness')
    required_line_count = fields.Integer(compute='_compute_readiness')
    stock_ready_line_count = fields.Integer(compute='_compute_readiness')
    shortage_line_count = fields.Integer(compute='_compute_readiness', search='_search_shortage')
    preparation_progress = fields.Float(compute='_compute_readiness')
    stock_readiness = fields.Selection([('exception', 'Review required'), ('shortage', 'Stock shortage'),
        ('preparation', 'Preparation required'), ('available', 'Stock prepared')], compute='_compute_readiness')
    preparation_overdue = fields.Boolean(compute='_compute_timing', search='_search_preparation_overdue')
    pickup_overdue = fields.Boolean(compute='_compute_timing', search='_search_pickup_overdue')
    no_show_review = fields.Boolean(compute='_compute_timing', search='_search_no_show_review')
    time_remaining = fields.Char(compute='_compute_timing')

    @api.depends('preparation_issue', 'timing_issue', 'exception', 'sale_order_id.gt_pickup_exception')
    def _compute_exception_display(self):
        for b in self:
            reason = (b.preparation_issue or '').lower()
            kind, severity = False, False
            if b.exception or b.sale_order_id.gt_pickup_exception:
                kind, severity = 'Scheduling exception', 'high'
            elif 'unexpected completed' in reason:
                kind, severity = 'Unexpected completed handover', 'critical'
            elif 'unsupported' in reason:
                kind, severity = 'Unsupported inventory route or product', 'high'
            elif 'warehouse' in reason or 'company' in reason:
                kind, severity = 'Store or company inconsistency', 'high'
            elif 'missing native' in reason:
                kind, severity = 'Missing native stock operations', 'high'
            elif 'tracking' in reason or 'serial' in reason or 'lot/' in reason:
                kind, severity = 'Stock tracking inconsistency', 'high'
            elif 'stock shortage' in reason:
                kind, severity = 'Stock shortage', 'warning'
            elif 'internal preparation' in reason or 'push rules' in reason:
                kind, severity = 'Internal preparation incomplete', 'warning'
            elif reason:
                kind, severity = 'Preparation revalidation required', 'warning'
            elif b.timing_issue:
                kind, severity = b.timing_issue, 'warning'
            b.exception_type = kind
            b.exception_severity = severity
            b.exception_status = 'open' if kind else 'clear'

    @api.depends('slot_id.start_datetime', 'location_id.preparation_minutes')
    def _compute_deadline(self):
        for booking in self:
            booking.preparation_deadline = booking.start_datetime - timedelta(minutes=booking.location_id.preparation_minutes)

    @api.depends('state', 'slot_id.start_datetime', 'slot_id.end_datetime', 'location_id.grace_minutes',
        'preparation_deadline', 'ready_datetime')
    def _compute_timing(self):
        now = fields.Datetime.now()
        for b in self:
            b.preparation_overdue = b.state in ('booked', 'preparing') and now >= b.preparation_deadline
            b.pickup_overdue = b.state == 'ready' and now > b.end_datetime
            b.no_show_review = (b.state == 'ready' and bool(b.ready_datetime) and b.ready_datetime <= b.start_datetime
                and now >= b.end_datetime + timedelta(minutes=b.location_id.grace_minutes))
            minutes = int((b.start_datetime - now).total_seconds() // 60)
            b.time_remaining = f'{abs(minutes)} min ' + ('before pickup' if minutes >= 0 else 'after pickup start')

    def _search_preparation_overdue(self, operator, value):
        if operator != '=' or value is not True:
            raise ValidationError('Use the positive overdue filter.')
        return [('state', 'in', ['booked', 'preparing']), ('preparation_deadline', '<=', fields.Datetime.now())]

    def _search_pickup_overdue(self, operator, value):
        if operator != '=' or value is not True:
            raise ValidationError('Use the positive overdue filter.')
        return [('state', '=', 'ready'), ('slot_id.end_datetime', '<', fields.Datetime.now())]

    def _search_no_show_review(self, operator, value):
        if operator != '=' or value is not True:
            raise ValidationError('Use the positive review filter.')
        # Grace varies by location; SQL uses UTC stored instants, not the browser clock.
        self.flush_model(['state', 'first_ready_at', 'slot_id', 'location_id'])
        self.env.cr.execute('''SELECT b.id FROM gt_pickup_booking b
            JOIN gt_pickup_slot s ON s.id=b.slot_id JOIN gt_pickup_location l ON l.id=b.location_id
            WHERE b.state='ready' AND b.ready_datetime <= s.start_datetime
            AND s.end_datetime + l.grace_minutes * interval '1 minute' <= %s''', [fields.Datetime.now()])
        return [('id', 'in', [r[0] for r in self.env.cr.fetchall()])]

    def _search_shortage(self, operator, value):
        # Stored issue is only a queue hint. Every action reads live stock again.
        if operator != '>' or value != 0:
            raise ValidationError('Use the stock shortage filter.')
        return [('preparation_issue', 'ilike', 'Stock shortage')]

    def _op_authorize(self, manager=False, responsible=False):
        self.ensure_one()
        self.check_access('read')
        if self.company_id not in self.env.companies:
            raise AccessError('Pickup company is outside the active companies.')
        if not self.env.su:
            user = self.env.user
            role = 'group_manager' if manager else 'group_operator'
            if not user.has_group('gt_click_collect_slots.' + role):
                raise AccessError('Your pickup role does not permit this action.')
            if user not in self.location_id.operator_ids and user != self.location_id.manager_id:
                raise AccessError('You are not assigned to this pickup location.')
            if responsible and user != self.assigned_user_id and not user.has_group('gt_click_collect_slots.group_manager'):
                raise AccessError('Only the assigned employee or a pickup manager may prepare this booking.')

    def _authorize(self, location):
        result = super()._authorize(location)
        if not self.env.su and self.env.user not in location.operator_ids and self.env.user != location.manager_id:
            raise AccessError('You are not assigned to this pickup location.')
        return result

    def _op_lock(self):
        """Same order/location/booking/slot order as scheduling, then native stock mutations."""
        self.ensure_one()
        self._order_lock(self.sale_order_id)
        self.location_id._lock()
        self.env.cr.execute('SELECT id FROM gt_pickup_booking WHERE id=%s FOR UPDATE', [self.id])
        self.invalidate_recordset()
        self.slot_id._lock()

    def _op_write(self, values):
        # Skip the foundation's deliberately forbidden generic booking.write.
        from .booking import Booking as FoundationBooking
        return super(FoundationBooking, self.sudo()).write(values)

    def _commitment_error(self, ignore_scheduling=False):
        self.ensure_one()
        o, location = self.sale_order_id, self.location_id
        if self.state not in ('booked', 'preparing', 'ready') or not self.booked_datetime or o.state != 'sale':
            return 'A confirmed native sale and committed booking are required.'
        if not ignore_scheduling and (self.exception or o.gt_pickup_exception):
            return 'An unresolved scheduling exception blocks preparation.'
        if (o.company_id != self.company_id or o.warehouse_id != self.warehouse_id or not location.active
                or not o.warehouse_id.active or not o.carrier_id.active or o.carrier_id.delivery_type != 'in_store'
                or o.warehouse_id not in o.carrier_id.warehouse_ids
                or (o.partner_shipping_id.pickup_location_data or {}).get('id') != self.warehouse_id.id
                or o.partner_shipping_id.pickup_delivery_method_id != o.carrier_id):
            return 'Pickup company, carrier or warehouse is inconsistent.'
        user = self.assigned_user_id
        if user and (not user.active or self.company_id not in user.company_ids
                or not user.has_group('gt_click_collect_slots.group_operator')
                or user not in location.operator_ids and user != location.manager_id):
            return 'Assigned employee is no longer authorized for this store and company.'
        self.slot_id._counts()
        if self.slot_id.held_count + self.slot_id.committed_count > self.slot_id.capacity:
            return 'Committed capacity is inconsistent.'
        return False

    def _stock_evidence(self, quant_records=None):
        """Live result in product UoM. Sum only final moves, never chain quantities."""
        self.ensure_one()
        order, warehouse = self.sale_order_id, self.warehouse_id
        lines = order.order_line.filtered(lambda l: not l.display_type and not l.is_delivery
            and l.product_id.type == 'consu' and l.product_uom_qty > 0)
        all_moves = order.order_line.move_ids
        finals = all_moves.filtered(lambda m: not m.origin_returned_move_id and m.location_id.usage != 'customer'
            and m.location_dest_id.usage == 'customer' and m.state != 'cancel')
        # Odoo 20 standard routes use push rules: final operations may only
        # be generated when the preceding transfer is completed. Map existing
        # sale-linked internal stages before a final picking exists.
        internal_types = warehouse.pick_type_id | warehouse.pack_type_id
        upstream = all_moves.filtered(lambda m: m.state != 'cancel' and not m.origin_returned_move_id
            and m.location_id.usage == 'internal' and m.location_dest_id.usage == 'internal'
            and m.picking_type_id in internal_types)
        frontier = (finals | upstream).move_orig_ids
        visited = finals | upstream
        for _depth in range(12):
            frontier = frontier - visited
            if not frontier:
                break
            upstream |= frontier
            visited |= frontier
            frontier = frontier.move_orig_ids
        errors = []
        if frontier - visited:
            errors.append('Unsupported inventory route: excessive move-chain depth.')
        if not lines:
            errors.append('No supported physical pickup lines.')
        expected_types = warehouse.out_type_id | warehouse.pick_type_id | warehouse.pack_type_id
        for move in finals | upstream:
            if (move.company_id != self.company_id or move.picking_id.company_id != self.company_id or move.product_id not in lines.product_id
                    or move.picking_type_id not in expected_types or move.picking_type_id.warehouse_id != warehouse
                    or move.location_id.usage != 'internal'
                    or not move.location_id._child_of(warehouse.view_location_id)
                    or move.origin_returned_move_id
                    or move.sale_line_id and move.sale_line_id.order_id != order
                    or move in upstream and (move.location_dest_id.usage != 'internal'
                        or not move.location_dest_id._child_of(warehouse.view_location_id))):
                errors.append('Unsupported inventory route or inconsistent warehouse operation.')
        final_source = (warehouse.lot_stock_id if warehouse.delivery_steps == 'ship_only'
            else warehouse.wh_output_stock_loc_id)
        if any(not m.location_id._child_of(final_source) for m in finals):
            errors.append('Unsupported inventory route: final handover source does not match warehouse delivery steps.')
        if any(m.state == 'done' for m in finals):
            errors.append('Unexpected completed customer handover.')
        if any(p.state == 'cancel' for p in (finals | upstream).picking_id):
            errors.append('Cancelled native operation is inconsistent with active stock moves.')
        if any(m.state != 'done' for m in upstream):
            errors.append('Required internal preparation is incomplete.')
        for picking in (upstream | finals).picking_id:
            if picking.move_ids.filtered(lambda m: m.state != 'cancel' and m not in visited):
                errors.append('Unsupported mixed-order inventory operation; manager review required.')
        # One bounded read for the exact reservation dimensions. Native move lines
        # can exist even when an inventory adjustment makes their backing stock unsafe.
        quants = quant_records if quant_records is not None else self.env['stock.quant'].search([
            ('company_id', '=', self.company_id.id), ('product_id', 'in', lines.product_id.ids),
            ('location_id', 'in', finals.move_line_ids.location_id.ids)])
        backing = {}
        for quant in quants:
            key = (quant.product_id.id, quant.location_id.id, quant.lot_id.id, quant.package_id.id, quant.owner_id.id)
            qty, reserved_qty = backing.get(key, (0, 0))
            backing[key] = (qty + quant.quantity, reserved_qty + quant.reserved_quantity)
        rows, serials = [], set()
        for line in lines:
            product, unit = line.product_id, line.product_id.uom_id
            required = line.product_uom_id._compute_quantity(line.product_uom_qty, unit)
            moves = finals.filtered(lambda m: m.sale_line_id == line and m.product_id == product)
            represented = sum(m.uom_id._compute_quantity(m.product_uom_qty, unit) for m in moves)
            reserved = 0.0
            problems = []
            if not product.is_storable:
                problems.append('Unsupported physical product: enable native inventory tracking.')
            if not moves:
                pending = upstream.filtered(lambda m: m.sale_line_id == line and m.state not in ('done', 'cancel'))
                if pending and warehouse.delivery_steps != 'ship_only':
                    problems.append('Final handover awaits native internal preparation and push rules.')
                else:
                    problems.append('Missing native stock operations.')
            if unit.compare(represented, required) != 0:
                problems.append('Native handover demand does not match the complete sale quantity.')
            required_stages = self.env['stock.picking.type']
            if warehouse.delivery_steps in ('pick_ship', 'pick_pack_ship'):
                required_stages |= warehouse.pick_type_id
            if warehouse.delivery_steps == 'pick_pack_ship':
                required_stages |= warehouse.pack_type_id
            for stage in required_stages:
                stage_moves = upstream.filtered(lambda m: m.picking_type_id == stage
                    and m.product_id == product and m.sale_line_id == line and m.state != 'cancel')
                completed = sum(m.quantity_product_uom for m in stage_moves if m.state == 'done')
                if not stage_moves:
                    if upstream.filtered(lambda m: m.sale_line_id == line and m.state not in ('done', 'cancel')):
                        problems.append('Required internal preparation is incomplete.')
                    else:
                        problems.append('Unsupported inventory route: missing required native preparation stage.')
                elif unit.compare(completed, required) < 0:
                    problems.append('Required internal preparation is incomplete.')
            for move in moves:
                for ml in move.move_line_ids:
                    qty = ml.uom_id._compute_quantity(ml.quantity, unit)
                    if unit.compare(qty, 0) <= 0:
                        continue
                    valid = (ml.product_id == product and ml.company_id == self.company_id
                        and ml.location_id._child_of(move.location_id)
                        and ml.location_dest_id == move.location_dest_id and not ml.owner_id)
                    if product.tracking in ('lot', 'serial'):
                        if not ml.lot_id or ml.lot_id.product_id != product or ml.lot_id.company_id and ml.lot_id.company_id != self.company_id:
                            valid = False
                            problems.append('Missing or invalid lot/serial assignment.')
                        if product.tracking == 'serial':
                            key = (product.id, ml.lot_id.id)
                            if unit.compare(qty, 1) != 0 or key in serials:
                                valid = False
                                problems.append('Invalid or duplicate serial allocation.')
                            serials.add(key)
                    if ml.package_id and ml.package_id.location_id != ml.location_id:
                        valid = False
                        problems.append('Source package location is inconsistent.')
                    key = (product.id, ml.location_id.id, ml.lot_id.id, ml.package_id.id, ml.owner_id.id)
                    physical, quant_reserved = backing.get(key, (0, 0))
                    if unit.compare(physical, quant_reserved) < 0 or unit.compare(quant_reserved, qty) < 0:
                        valid = False
                        problems.append('Native reservation is not backed by sufficient physical stock.')
                    if not valid:
                        problems.append('Invalid native reservation or tracking evidence.')
                    elif move.state in ('assigned', 'partially_available') and product.is_storable:
                        reserved += qty
            missing = max(0, required - reserved)
            if unit.compare(reserved, required) > 0:
                problems.append('Reserved quantity exceeds the complete order quantity.')
            errors.extend(problems)
            rows.append({'line': line, 'required': required, 'represented': represented,
                'ready': min(required, reserved), 'missing': missing, 'moves': moves,
                'problem': '\n'.join(sorted(set(problems)))})
        return rows, upstream.picking_id, finals.picking_id, sorted(set(errors))

    def _compute_readiness(self):
        # Batch the authoritative quant read across the visible list page.
        moves = self.sale_order_id.order_line.move_ids.filtered(lambda m: m.location_dest_id.usage == 'customer')
        quants = self.env['stock.quant'].search([('company_id', 'in', self.company_id.ids),
            ('product_id', 'in', moves.product_id.ids), ('location_id', 'in', moves.move_line_ids.location_id.ids)])
        for b in self:
            rows, upstream, final, errors = b._stock_evidence(quant_records=quants.filtered(lambda q: q.company_id == b.company_id))
            b.preparation_picking_ids, b.handover_picking_ids = upstream, final
            b.required_line_count = len(rows)
            b.shortage_line_count = sum(r['line'].product_id.uom_id.compare(r['missing'], 0) > 0 for r in rows)
            b.stock_ready_line_count = len(rows) - b.shortage_line_count
            b.preparation_progress = 100 * b.stock_ready_line_count / len(rows) if rows else 0
            b.stock_readiness = ('exception' if errors else 'shortage' if b.shortage_line_count else 'available')

    def _fingerprint(self):
        rows, upstream, final, errors = self._stock_evidence()
        moves = (upstream | final).move_ids
        data = ([(r['line'].id, r['required'], r['ready'], r['represented']) for r in rows],
            [(m.id, m.state, m.product_uom_qty, m.location_id.id, m.location_dest_id.id) for m in moves],
            [(ml.id, ml.quantity, ml.uom_id.id, ml.lot_id.id, ml.package_id.id, ml.result_package_id.id,
              ml.location_id.id, ml.location_dest_id.id) for ml in moves.move_line_ids], errors)
        return hashlib.sha256(repr(data).encode()).hexdigest()

    def _set_issue(self, reason):
        reason = safe_reason(reason)
        old = self.preparation_issue
        if old == (reason or False):
            return
        self._op_write({'preparation_issue': reason or False, 'issue_since': fields.Datetime.now() if reason else False})
        self._event('preparation_exception' if reason else 'preparation_exception_resolved', self.state, self.state, reason=reason or old)
        order = self.sale_order_id
        summary = 'Review pickup preparation: ' + self.name
        activities = order.sudo().activity_ids.filtered(lambda a: a.summary == summary)
        manager = self.location_id.manager_id
        if reason and manager and manager.active:
            if not activities:
                order.sudo().activity_schedule('mail.mail_activity_data_todo', user_id=manager.id,
                    summary=summary, note='Review the authorized pickup preparation queue.')
        elif activities:
            activities.action_done()

    def _sync_checklist(self, rows):
        existing = self.checklist_ids.sale_line_id
        values = [{'booking_id': self.id, 'sale_line_id': r['line'].id} for r in rows if r['line'] not in existing]
        if values:
            self.env['gt.pickup.check']._create_checks(values)

    def _recheck(self):
        rows, upstream, final, errors = self._stock_evidence()
        self._sync_checklist(rows)
        reason = self._commitment_error()
        shortages = [f"{r['line'].product_id.display_name}: missing {r['missing']:g} {r['line'].product_id.uom_id.name}"
            for r in rows if r['line'].product_id.uom_id.compare(r['missing'], 0) > 0]
        issue = '\n'.join(filter(None, [reason, *errors, 'Stock shortage: ' + '; '.join(shortages) if shortages else None]))
        self._op_write({'last_stock_check': fields.Datetime.now()})
        self._set_issue(issue)
        if self.state == 'ready' and (issue or not self._checks_valid()):
            self._invalidate_preparation(issue or 'Preparation checks have changed.')
        self.invalidate_recordset()
        return not issue

    def action_claim(self):
        self._op_authorize()
        if not self.location_id.allow_operator_claim:
            raise AccessError('Operator claims are disabled for this store.')
        self._op_lock()
        if self.state not in ('booked', 'preparing', 'ready'):
            raise ValidationError('Only confirmed active bookings can be claimed.')
        if self.assigned_user_id == self.env.user:
            return True
        if self.assigned_user_id:
            raise ValidationError('Another employee has already claimed this booking.')
        return self._assign_user(self.env.user)

    def _assign_user(self, user, reason=None, expected_user=None):
        self.ensure_one()
        user.ensure_one()
        if self.state not in ('booked', 'preparing', 'ready'):
            raise ValidationError('Only confirmed active bookings can be assigned.')
        if (not user.active or user.share or not user.has_group('gt_click_collect_slots.group_operator')
                or self.company_id not in user.company_ids
                or user not in self.location_id.operator_ids and user != self.location_id.manager_id):
            raise ValidationError('Choose an active pickup employee authorized for this store and company.')
        if expected_user is not None and self.assigned_user_id.id != expected_user:
            raise ValidationError('Assignment changed. Reopen the assignment form.')
        if user == self.assigned_user_id:
            return True
        old = self.assigned_user_id
        if old and not safe_reason(reason):
            raise ValidationError('Reassignment requires a reason.')
        self._op_write({'assigned_user_id': user.id, 'assigned_at': fields.Datetime.now(), 'assigned_by_id': self.env.uid})
        self._event('employee_reassigned' if old else 'employee_assigned', self.state, self.state,
            reason=f'User {old.id or 0} -> {user.id}; {safe_reason(reason) or "Claim/assignment"}')
        return True

    def action_start_preparation(self):
        self._op_authorize(responsible=True)
        self._op_lock()
        if reason := self._commitment_error():
            raise ValidationError(reason)
        if self.state == 'preparing':
            return True
        if self.state != 'booked' or not self.assigned_user_id or not self.assigned_user_id.active:
            raise ValidationError('Assign an active employee to a confirmed booking first.')
        rows, upstream, final, errors = self._stock_evidence()
        # Missing/unsupported stock is visible and persistent; the action returns normally.
        if not rows or not (final or upstream) or any('Unsupported' in e or 'Missing native' in e or 'Unexpected' in e for e in errors):
            self._recheck()
            return False
        self._op_write({'state': 'preparing', 'preparation_datetime': fields.Datetime.now(), 'prepared_by_id': self.env.uid})
        self._event('preparation_started', 'booked', 'preparing')
        self._recheck()
        return True

    def action_recheck_stock(self):
        self._op_authorize()
        self._op_lock()
        if self.state not in ('booked', 'preparing', 'ready'):
            raise ValidationError('Only active confirmed bookings can be reassessed.')
        return self._recheck()

    def action_reserve_stock(self):
        self._op_authorize(responsible=True)
        self._op_lock()
        if reason := self._commitment_error():
            raise ValidationError(reason)
        rows, upstream, final, errors = self._stock_evidence()
        if any('Unsupported' in e or 'Unexpected' in e for e in errors):
            raise ValidationError('\n'.join(errors))
        pickings = (upstream | final).filtered(lambda p: p.state not in ('done', 'cancel'))
        pickings.check_access('write')
        pickings.move_ids.check_access('write')
        # Native action_assign respects stock availability; no force_qty and no sudo.
        for picking in pickings.sorted('id'):
            if picking.move_ids.filtered(lambda m: m.state in ('confirmed', 'waiting', 'partially_available')):
                picking.action_assign()
        return self._recheck()

    def _checks_valid(self):
        rows, _up, _final, _errors = self._stock_evidence()
        checks = self.checklist_ids.filtered(lambda c: c.sale_line_id in self.sale_order_id.order_line)
        fingerprint = self._fingerprint()
        return bool(rows) and all(any(c.sale_line_id == r['line'] and c.checked_at and c.evidence_hash == fingerprint for c in checks) for r in rows)

    def action_complete_checks(self):
        self._op_authorize(responsible=True)
        self._op_lock()
        if self.state != 'preparing':
            raise ValidationError('Start preparation first.')
        if not self._recheck():
            return False
        fingerprint = self._fingerprint()
        changed = False
        for check in self.checklist_ids.filtered(lambda c: c.sale_line_id in self.sale_order_id.order_line):
            if check.evidence_hash != fingerprint or not check.checked_at:
                check._record_check(fingerprint)
                changed = True
        if changed:
            self._op_write({'preparation_completed_at': fields.Datetime.now(), 'prepared_by_id': self.env.uid})
            self._event('preparation_checklist_completed', self.state, self.state)
        return True

    def action_mark_ready(self):
        self._op_authorize(responsible=True)
        self._op_lock()
        if self.state == 'ready':
            return self._recheck()
        if self.state != 'preparing':
            raise ValidationError('Only an order in preparation can become ready.')
        if not self._recheck():
            return False
        if not self._checks_valid():
            raise ValidationError('Complete the physical product checks against the current stock preparation.')
        now = fields.Datetime.now()
        self._op_write({'state': 'ready', 'ready_datetime': now, 'ready_by_id': self.env.uid,
            'first_ready_at': self.first_ready_at or now})
        self._event('ready', 'preparing', 'ready')
        self._after_ready()
        return True

    def _after_ready(self):
        """Phase 4: issue secure credentials and notify only after validated readiness."""

    def _after_readiness_invalidated(self):
        """Phase 4: invalidate any outstanding collection credentials."""

    def _invalidate_preparation(self, reason):
        if self.state not in ('preparing', 'ready'):
            return
        previous = self.state
        self.checklist_ids._clear_checks()
        self._op_write({'state': 'preparing'})
        self._set_issue(reason)
        if previous == 'ready':
            self._event('readiness_invalidated', previous, 'preparing', reason=reason)
            self._after_readiness_invalidated()

    def action_mark_no_show(self):
        self._op_authorize(manager=True)
        return self._op_wizard('no_show')

    def _mark_no_show(self, reason):
        self._op_authorize(manager=True)
        self._op_lock()
        if not safe_reason(reason):
            raise ValidationError('A no-show decision requires a reason.')
        if self.state != 'ready':
            raise ValidationError('Only a ready order can enter customer no-show review.')
        if not self._recheck() or not self._checks_valid():
            return False
        if not self.no_show_review:
            raise ValidationError('No-show review requires on-time readiness and expiry of the store grace period.')
        self._op_write({'state': 'no_show', 'no_show_at': fields.Datetime.now(),
            'no_show_by_id': self.env.uid, 'no_show_reason': safe_reason(reason)})
        self._event('no_show', 'ready', 'no_show', reason=reason)
        self._after_readiness_invalidated()
        return True

    def _recover_no_show(self, destination, reason):
        self._op_authorize(manager=True)
        self._locked(destination)
        if self.state != 'no_show' or not safe_reason(reason):
            raise ValidationError('A no-show booking and recovery reason are required.')
        if self.sudo().search_count([('sale_order_id', '=', self.sale_order_id.id),
                ('id', '!=', self.id), ('state', 'in', ['held', 'booked', 'preparing', 'ready', 'collected'])]):
            raise ValidationError('This order already has a replacement pickup booking.')
        if destination == self.slot_id:
            raise ValidationError('Choose a new pickup slot.')
        self._validate(self.sale_order_id, destination, confirmation=True)
        destination._counts()
        if not destination.available_capacity:
            raise ValidationError('Destination is full.')
        # Keep the original no-show booking consuming its historical capacity.
        # A dedicated recovery service releases the uniqueness constraint only for
        # this historical state, and creates a new committed booking atomically.
        from .booking import Booking as FoundationBooking
        reference = self.env.ref('gt_click_collect_slots.sequence_booking').sudo()._next()
        replacement = super(FoundationBooking, self.sudo()).create({'name': reference,
            'location_id': self.location_id.id, 'slot_id': destination.id, 'sale_order_id': self.sale_order_id.id,
            'state': 'booked', 'booked_datetime': fields.Datetime.now(), 'assigned_user_id': self.assigned_user_id.id})
        replacement._event('no_show_recovery', 'no_show', 'booked', old_slot=self.slot_id, reason=reason)
        if self.assigned_user_id:
            replacement._op_write({'assigned_at': fields.Datetime.now(), 'assigned_by_id': self.env.uid})
            replacement._event('employee_assigned', 'booked', 'booked',
                reason=f'Recovered from {self.name}; user {self.assigned_user_id.id}')
        self._event('no_show_recovered', 'no_show', 'no_show', reason=f'{replacement.name}: {safe_reason(reason)}')
        return replacement

    def _cancel(self, reason):
        if self.state == 'no_show':
            raise ValidationError('No-show capacity is historical. Use native sale cancellation or the no-show recovery workflow.')
        if self.state in ('preparing', 'ready'):
            self._locked()
            if not safe_reason(reason):
                raise ValidationError('Cancellation requires a reason.')
            previous = self.state
            self._after_readiness_invalidated()
            self._op_write({'state': 'cancelled', 'cancelled_datetime': fields.Datetime.now(), 'cancellation_reason': safe_reason(reason)})
            self._event('cancelled', previous, 'cancelled', reason=reason)
            return self
        return super()._cancel(reason)

    def _reschedule(self, destination, reason=None):
        if self.state in ('preparing', 'ready'):
            self._op_authorize(manager=True)
            self._locked(destination)
            if not safe_reason(reason):
                raise ValidationError('Manager rescheduling after preparation requires a reason.')
            self._validate(self.sale_order_id, destination, confirmation=True)
            if destination == self.slot_id:
                return self
            destination._counts()
            if not destination.available_capacity:
                raise ValidationError('Destination is full.')
            previous_slot = self.slot_id
            self._invalidate_preparation('Manager rescheduling requires preparation revalidation.')
            self._op_write({'slot_id': destination.id, 'state': 'booked'})
            self._event('rescheduled', 'preparing', 'booked', old_slot=previous_slot, reason=reason)
            return self
        return super()._reschedule(destination, reason=reason)

    def _flag_exception(self, reason):
        result = super()._flag_exception(reason)
        self._invalidate_preparation('Scheduling exception: ' + safe_reason(reason))
        return result

    def _resolve_exception(self, reason):
        if self.state in ('preparing', 'ready'):
            self._op_authorize(manager=True)
            self._op_lock()
            if not safe_reason(reason):
                raise ValidationError('A resolution reason is required.')
            if error := self._commitment_error(ignore_scheduling=True):
                raise ValidationError(error)
            if self.exception:
                self._op_write({'exception': False, 'exception_reason': False})
                self.sale_order_id._gt_metadata({'gt_pickup_exception': False, 'gt_pickup_exception_reason': False})
                self._event('exception_resolved', self.state, self.state, reason=reason)
            self._recheck()
            return
        return super()._resolve_exception(reason)

    def _op_wizard(self, operation):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'gt.pickup.operation', 'view_mode': 'form',
            'target': 'new', 'context': {'default_booking_id': self.id, 'default_operation': operation,
            'default_expected_user_id': self.assigned_user_id.id}}

    def action_assign_employee(self):
        self._op_authorize(manager=True)
        return self._op_wizard('assign')

    def action_operational_review(self):
        self._op_authorize(manager=True)
        return self._op_wizard('review')

    def action_open_inventory(self):
        self._op_authorize()
        _rows, upstream, final, _errors = self._stock_evidence()
        (upstream | final).check_access('read')
        return {'type': 'ir.actions.act_window', 'res_model': 'stock.picking', 'view_mode': 'list,form',
            'domain': [('id', 'in', (upstream | final).ids)]}

    @api.model
    def _cron_operations(self, batch_size=100):
        if not self.env.su:
            raise AccessError('Scheduled checks require the system service.')
        companies = self.env['res.company'].sudo().search([])
        bookings = self.with_context(allowed_company_ids=companies.ids).search([
            ('state', 'in', ['booked', 'preparing', 'ready'])],
            order='operations_checked_at,id', limit=min(max(batch_size, 1), 500))
        for booking in bookings:
            b = booking.with_company(booking.company_id)
            b._op_lock()
            if b.state not in ('booked', 'preparing', 'ready'):
                continue
            b._recheck()
            timing = ('No-show review required' if b.no_show_review else
                'Customer pickup overdue' if b.pickup_overdue else 'Preparation overdue: retailer delay' if b.preparation_overdue else False)
            if timing != (b.timing_issue or False):
                b._op_write({'timing_issue': timing})
                if timing:
                    b._event('overdue_review', b.state, b.state, reason=timing)
                summary = 'Review pickup timing: ' + b.name
                activities = b.sale_order_id.sudo().activity_ids.filtered(lambda a: a.summary == summary)
                manager = b.location_id.manager_id
                if timing and manager and manager.active and not activities:
                    b.sale_order_id.sudo().activity_schedule('mail.mail_activity_data_todo', user_id=manager.id,
                        summary=summary, note='Review pickup timing in the operations desk.')
                elif not timing and activities:
                    activities.action_done()
            b._op_write({'operations_checked_at': fields.Datetime.now()})

    def init(self):
        super().init()
        self.env.cr.execute('DROP INDEX IF EXISTS gt_pickup_booking_order_unique')
        self.env.cr.execute("CREATE UNIQUE INDEX gt_pickup_booking_order_unique ON gt_pickup_booking(sale_order_id) WHERE state NOT IN ('cancelled','expired','no_show')")


class Check(models.Model):
    _name = 'gt.pickup.check'
    _description = 'Physical pickup preparation check'

    booking_id = fields.Many2one('gt.pickup.booking', required=True, ondelete='restrict', index=True)
    sale_line_id = fields.Many2one('sale.order.line', required=True, ondelete='restrict')
    company_id = fields.Many2one(related='booking_id.company_id', store=True)
    location_id = fields.Many2one(related='booking_id.location_id', store=True)
    product_id = fields.Many2one(related='sale_line_id.product_id')
    sku = fields.Char(related='product_id.default_code')
    uom_id = fields.Many2one(related='product_id.uom_id')
    tracking = fields.Selection(related='product_id.tracking')
    ordered_qty = fields.Float(related='sale_line_id.product_uom_qty')
    ordered_uom_id = fields.Many2one(string='Ordered unit', related='sale_line_id.product_uom_id')
    required_qty = fields.Float(compute='_compute_evidence')
    ready_qty = fields.Float(compute='_compute_evidence')
    missing_qty = fields.Float(compute='_compute_evidence')
    operation_ids = fields.Many2many('stock.picking', compute='_compute_evidence')
    status = fields.Char(compute='_compute_evidence')
    checked_at = fields.Datetime(readonly=True)
    checked_by_id = fields.Many2one('res.users', readonly=True)
    evidence_hash = fields.Char(readonly=True)
    _unique_line = models.Constraint('UNIQUE(booking_id,sale_line_id)', 'One check per booking product line.')

    def _compute_evidence(self):
        for booking in self.booking_id:
            rows, _up, _final, _errors = booking._stock_evidence()
            by_line = {r['line'].id: r for r in rows}
            fingerprint = booking._fingerprint()
            for check in self.filtered(lambda c: c.booking_id == booking):
                row = by_line.get(check.sale_line_id.id)
                check.required_qty = row['required'] if row else 0
                check.ready_qty = row['ready'] if row else 0
                check.missing_qty = row['missing'] if row else 0
                check.operation_ids = row['moves'].picking_id if row else False
                check.status = ('Removed/nonphysical line' if not row else row['problem'] or
                    ('Waiting for stock' if check.uom_id.compare(row['missing'], 0) > 0 else
                     'Prepared' if check.checked_at and check.evidence_hash == fingerprint else 'Physical check required'))

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError('Use the preparation service.')

    @api.model
    def _create_checks(self, values):
        return super(Check, self.sudo()).create(values)

    def write(self, vals):
        raise AccessError('Use validated physical checking actions.')

    def unlink(self):
        raise AccessError('Preparation evidence is retained.')

    def _record_check(self, fingerprint):
        super(Check, self.sudo()).write({'checked_at': fields.Datetime.now(), 'checked_by_id': self.env.uid, 'evidence_hash': fingerprint})

    def _clear_checks(self):
        super(Check, self.sudo()).write({'evidence_hash': False})


class Operation(models.TransientModel):
    _name = 'gt.pickup.operation'
    _description = 'Pickup operational decision'

    booking_id = fields.Many2one('gt.pickup.booking', required=True)
    location_id = fields.Many2one(related='booking_id.location_id')
    operation = fields.Selection([('assign', 'Assign employee'), ('review', 'Review / resolve'),
        ('no_show', 'Mark no-show'), ('recover', 'Recover no-show')], required=True)
    user_id = fields.Many2one('res.users')
    eligible_user_ids = fields.Many2many('res.users', compute='_compute_eligible_users')
    expected_user_id = fields.Many2one('res.users', readonly=True)
    destination_id = fields.Many2one('gt.pickup.slot')
    priority = fields.Selection([('0', 'Normal'), ('1', 'High'), ('2', 'Urgent')], default='0', required=True)
    reason = fields.Text(required=True)

    def _compute_eligible_users(self):
        for operation in self:
            operation.booking_id._op_authorize(manager=True)
            operation.eligible_user_ids = (operation.location_id.operator_ids | operation.location_id.manager_id).filtered('active')

    def action_apply(self):
        self.ensure_one()
        self.check_access('write')
        b = self.booking_id
        b._op_authorize(manager=True)
        b._op_lock()
        if not safe_reason(self.reason):
            raise ValidationError('A reason is required.')
        if self.operation == 'assign':
            if not self.user_id:
                raise ValidationError('Choose an employee.')
            b._assign_user(self.user_id, self.reason, expected_user=self.expected_user_id.id)
        elif self.operation == 'no_show':
            b._mark_no_show(self.reason)
        elif self.operation == 'recover':
            if not self.destination_id:
                raise ValidationError('Choose a new pickup slot.')
            b._recover_no_show(self.destination_id, self.reason)
        elif self.operation == 'review':
            b._op_write({'priority': self.priority, 'operational_notes': safe_reason(self.reason)})
            b._event('operational_review', b.state, b.state, reason=self.reason)
            if b.state in ('booked', 'preparing', 'ready'):
                b._recheck()
        return {'type': 'ir.actions.act_window_close'}
