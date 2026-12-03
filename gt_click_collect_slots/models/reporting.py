"""Authorized, explicit reporting dimensions; no client-supplied domains or sudo totals."""
from datetime import datetime, time, timedelta
import pytz

from odoo import api, fields, models
from odoo.fields import Domain
from odoo.exceptions import AccessError, ValidationError


class Booking(models.Model):
    _inherit = 'gt.pickup.booking'

    report_cycle_start = fields.Datetime(string='Latest preparation cycle start', readonly=True, copy=False)
    report_ready_at = fields.Datetime(string='Latest valid ready time', readonly=True, copy=False)
    report_deadline = fields.Datetime(string='Completion deadline snapshot', readonly=True, copy=False)
    report_preparer_id = fields.Many2one('res.users', string='Actual preparation employee', readonly=True, copy=False)
    preparation_minutes_valid = fields.Float(string='Valid preparation minutes', compute='_compute_report_metrics', store=True, aggregator='sum',
        help='Additive minutes. Divide total minutes by total valid preparation samples for an average; missing cycles have no sample.')
    preparation_sample = fields.Integer(string='Valid preparation samples', compute='_compute_report_metrics', store=True)
    preparation_on_time = fields.Integer(string='On-time completed preparations', compute='_compute_report_metrics', store=True)
    preparation_eligible = fields.Integer(string='Eligible deadline samples', compute='_compute_report_metrics', store=True)
    ready_before_pickup = fields.Integer(compute='_compute_report_metrics', store=True)
    collected_count = fields.Integer(compute='_compute_report_metrics', store=True)
    cancelled_count = fields.Integer(compute='_compute_report_metrics', store=True)
    no_show_count = fields.Integer(compute='_compute_report_metrics', store=True)
    collection_timing = fields.Selection([('early', 'Early'), ('on_time', 'On time'), ('late', 'Late')],
        compute='_compute_report_metrics', store=True)
    collection_delay_minutes = fields.Float(compute='_compute_report_metrics', store=True)
    ready_collection_minutes = fields.Float(compute='_compute_report_metrics', store=True)
    ready_collection_sample = fields.Integer(compute='_compute_report_metrics', store=True)
    issue_age_label = fields.Char(string='Current issue age', compute='_compute_issue_age',
        help='Elapsed hours since the recorded issue start. N/A means historical timing evidence is missing.')

    @api.depends('issue_since', 'preparation_issue', 'timing_issue', 'exception')
    def _compute_issue_age(self):
        for booking in self:
            if not (booking.preparation_issue or booking.timing_issue or booking.exception):
                booking.issue_age_label = False
            elif booking.issue_since:
                hours = max(0, (fields.Datetime.now()-booking.issue_since).total_seconds()/3600)
                booking.issue_age_label = self.env._('%(hours)s hours', hours=round(hours, 1))
            else:
                booking.issue_age_label = self.env._('N/A')

    @api.depends('report_cycle_start', 'report_ready_at', 'report_deadline', 'state',
        'collection_verified', 'collected_datetime', 'slot_id.start_datetime', 'slot_id.end_datetime')
    def _compute_report_metrics(self):
        for b in self:
            valid = bool(b.report_ready_at and b.report_cycle_start and b.report_ready_at >= b.report_cycle_start)
            collected = b.state == 'collected' and b.collection_verified and bool(b.collected_datetime)
            b.preparation_sample = int(valid)
            b.preparation_minutes_valid = (b.report_ready_at-b.report_cycle_start).total_seconds()/60 if valid else 0
            b.preparation_eligible = int(valid and bool(b.report_deadline))
            b.preparation_on_time = int(valid and bool(b.report_deadline) and b.report_ready_at <= b.report_deadline)
            b.ready_before_pickup = int(valid and b.report_ready_at <= b.start_datetime)
            b.collected_count = int(collected)
            b.cancelled_count = int(b.state == 'cancelled')
            b.no_show_count = int(b.state == 'no_show')
            b.collection_timing = ('early' if b.collected_datetime < b.start_datetime else
                'late' if b.collected_datetime > b.end_datetime else 'on_time') if collected else False
            b.collection_delay_minutes = max(0, (b.collected_datetime-b.end_datetime).total_seconds()/60) if collected else 0
            ready_valid = collected and valid and b.collected_datetime >= b.report_ready_at
            b.ready_collection_sample = int(bool(ready_valid))
            b.ready_collection_minutes = (b.collected_datetime-b.report_ready_at).total_seconds()/60 if ready_valid else 0

    def _event(self, kind, previous, new, old_slot=None, reason=None):
        result = super()._event(kind, previous, new, old_slot=old_slot, reason=reason)
        if kind in ('preparation_started', 'readiness_invalidated'):
            self._op_write({'report_cycle_start': fields.Datetime.now(), 'report_ready_at': False,
                'report_preparer_id': False, 'report_deadline': False})
        elif kind == 'ready':
            self._op_write({'report_ready_at': fields.Datetime.now(), 'report_deadline': self.preparation_deadline,
                'report_preparer_id': self.prepared_by_id.id or self.env.uid})
        elif kind == 'rescheduled':
            self._op_write({'report_cycle_start': False, 'report_ready_at': False, 'report_preparer_id': False, 'report_deadline': False})
        return result


class Dashboard(models.AbstractModel):
    _name = 'gt.pickup.dashboard'
    _description = 'Click & Collect operations analytics'

    def _midnight(self, tz, day):
        """Earliest real instant of a local day, including midnight DST changes."""
        midnight = datetime.combine(day, time())
        for minute in range(1441):
            candidate = midnight+timedelta(minutes=minute)
            try:
                instant = tz.localize(candidate, is_dst=None)
            except pytz.NonExistentTimeError:
                continue
            except pytz.AmbiguousTimeError:
                instant = min(tz.localize(candidate, is_dst=True).astimezone(pytz.UTC),
                    tz.localize(candidate, is_dst=False).astimezone(pytz.UTC))
            return instant.astimezone(pytz.UTC).replace(tzinfo=None)
        raise ValidationError(self.env._('Could not resolve this store-local reporting date.'))

    def _scope(self, filters):
        if not self.env.user.has_group('gt_click_collect_slots.group_operator'):
            raise AccessError(self.env._('Pickup operator access is required.'))
        if not isinstance(filters, dict) or set(filters)-{'period', 'date_from', 'date_to', 'company_id', 'location_id', 'employee_id'}:
            raise ValidationError(self.env._('Unsupported reporting filters.'))
        manager = self.env.user.has_group('gt_click_collect_slots.group_manager')
        locations = self.env['gt.pickup.location'].with_context(active_test=False).search([], limit=201)
        if len(locations) > 200:
            raise ValidationError(self.env._('Reporting supports at most 200 authorized pickup locations.'))
        for key in ('company_id', 'location_id', 'employee_id'):
            if filters.get(key) and (type(filters[key]) is not int or filters[key] <= 0):
                raise ValidationError(self.env._('Invalid reporting identifier.'))
        company = filters.get('company_id')
        if company and company not in self.env.companies.ids:
            raise AccessError(self.env._('Company is outside the active companies.'))
        location = filters.get('location_id')
        if location and location not in locations.ids:
            raise AccessError(self.env._('Pickup location is outside your reporting scope.'))
        if company:
            locations = locations.filtered(lambda l: l.company_id.id == company)
        if location:
            locations = locations.filtered(lambda l: l.id == location)
            if not locations:
                raise ValidationError(self.env._('Location and company must match.'))
        employees = (locations.operator_ids | locations.manager_id).filtered('active')
        if not manager:
            employees = employees.filtered(lambda u: u.id == self.env.uid)
        employee = filters.get('employee_id')
        if employee and employee not in employees.ids:
            raise AccessError(self.env._('Employee is outside your reporting scope.'))
        period = filters.get('period', 'today')
        if period not in ('today', 'tomorrow', 'week', 'month', '7days', '30days', 'custom'):
            raise ValidationError(self.env._('Invalid reporting period.'))
        now = fields.Datetime.now()
        ranges = []
        for loc in locations:
            tz = pytz.timezone(loc.timezone)
            today = pytz.UTC.localize(now).astimezone(tz).date()
            start = end = today
            if period == 'tomorrow':
                start = end = today+timedelta(days=1)
            elif period == 'week':
                start = today-timedelta(days=today.weekday())
                end = start+timedelta(days=6)
            elif period == 'month':
                start = today.replace(day=1)
                end = (start.replace(day=28)+timedelta(days=4)).replace(day=1)-timedelta(days=1)
            elif period in ('7days', '30days'):
                start = today-timedelta(days=int(period[:-4])-1)
            elif period == 'custom':
                start, end = self._dates(filters)
            try:
                utc_start = self._midnight(tz, start)
                utc_end = self._midnight(tz, end+timedelta(days=1))
            except (OverflowError, ValueError):
                raise ValidationError(self.env._('These dates are outside the supported reporting calendar.')) from None
            ranges.append((loc, start, end, utc_start, utc_end))
        if period == 'custom':
            self._dates(filters)  # Validate even when there are no authorized stores.
        return locations, employees, employee, manager, now, ranges

    def _dates(self, filters):
        try:
            if any(type(filters.get(key)) is not str or len(filters[key]) != 10 for key in ('date_from', 'date_to')):
                raise ValueError()
            start, end = (fields.Date.to_date(filters.get(k)) for k in ('date_from', 'date_to'))
            if not start or not end or not 0 <= (end-start).days <= 365:
                raise ValueError()
        except (TypeError, ValueError):
            raise ValidationError(self.env._('Select a valid date range of at most 366 days.')) from None
        return start, end

    def _domain(self, ranges, dimension='pickup_date', employee=None):
        parts = []
        for loc, start, end, utc_start, utc_end in ranges:
            low, high = (start, end+timedelta(days=1)) if dimension in ('pickup_date', 'local_date') else (utc_start, utc_end)
            parts.append([('location_id', '=', loc.id), (dimension, '>=', str(low)), (dimension, '<', str(high))])
        domain = Domain.OR(parts)
        if employee:
            domain &= Domain('assigned_user_id', '=', employee)
        return list(domain)

    def _metrics(self, filters):
        locations, employees, employee, manager, now, ranges = self._scope(filters)
        cohort = self._domain(ranges, employee=employee)
        confirmed = cohort+[('booked_datetime', '!=', False)]
        overdue_parts = [[('location_id', '=', loc.id), ('slot_id.end_datetime', '<', str(now-timedelta(minutes=loc.grace_minutes)))]
            for loc in locations]
        overdue = list(Domain.AND([confirmed, [('state', 'in', ['booked', 'preparing', 'ready'])], Domain.OR(overdue_parts)]))
        exception = ['|', '|', ('exception', '=', True), ('preparation_issue', '!=', False), ('timing_issue', '!=', False)]
        notification = self._domain(ranges, 'created_at')
        if employee:
            notification += [('booking_id.assigned_user_id', '=', employee)]
        definitions = {
            'total': ('gt.pickup.booking', confirmed),
            'awaiting': ('gt.pickup.booking', confirmed+[('state', '=', 'booked')]),
            'preparing': ('gt.pickup.booking', confirmed+[('state', '=', 'preparing')]),
            'ready': ('gt.pickup.booking', confirmed+[('state', '=', 'ready')]),
            'collected': ('gt.pickup.booking', confirmed+[('collected_count', '=', 1)]),
            'overdue': ('gt.pickup.booking', overdue),
            'no_show': ('gt.pickup.booking', confirmed+[('state', '=', 'no_show'),
                ('event_ids', 'not any', [('event_type', '=', 'no_show_recovered')])]),
            'cancelled': ('gt.pickup.booking', cohort+[('state', '=', 'cancelled')]),
            'holds': ('gt.pickup.booking', cohort+[('state', '=', 'held'), ('hold_expiry', '>', str(now))]),
            'exceptions': ('gt.pickup.booking', cohort+exception),
            'unassigned': ('gt.pickup.booking', confirmed+[('assigned_user_id', '=', False), ('state', 'in', ['booked', 'preparing'])]),
            'failures': ('gt.pickup.notification', notification+[('state', '=', 'failed')]),
            'shortages': ('gt.pickup.booking', confirmed+[('preparation_issue', 'ilike', 'Stock shortage')]),
            'prep_overdue': ('gt.pickup.booking', confirmed+[('preparation_overdue', '=', True)]),
            'upcoming': ('gt.pickup.booking', confirmed+[('state', 'in', ['booked', 'preparing', 'ready'])]),
        }
        if manager and self.env['sale.order'].has_access('read'):
            review_scope = Domain.OR([[('gt_pickup_exception_location_id', '=', loc.id),
                ('gt_pickup_exception_at', '>=', str(low)), ('gt_pickup_exception_at', '<', str(high))]
                for loc, _start, _end, low, high in ranges])
            review = list(review_scope & Domain('gt_pickup_exception', '=', True))
            if employee:
                review += [('gt_pickup_booking_ids', 'any', [('assigned_user_id', '=', employee)])]
            definitions['scheduling_issues'] = ('sale.order', review)
        return locations, employees, employee, manager, now, ranges, cohort, confirmed, notification, definitions

    @api.model
    def open_metric(self, metric, filters=None):
        *_, definitions = self._metrics(filters or {})
        if metric not in definitions:
            raise ValidationError(self.env._('Unknown reporting metric.'))
        model, domain = definitions[metric]
        return {'type': 'ir.actions.act_window', 'name': self.env._('Click & Collect analysis'),
            'res_model': model, 'views': [(False, 'list'), (False, 'form')],
            'domain': domain, 'context': {'create': False, 'pickup_preparation_queue': True}}

    @api.model
    def get_dashboard(self, filters=None):
        locations, employees, employee, manager, now, ranges, cohort, confirmed, notification, definitions = self._metrics(filters or {})
        bookings = self.env['gt.pickup.booking']
        kpis = {key: self.env[model].search_count(domain) for key, (model, domain) in definitions.items()}
        totals = bookings._read_group(confirmed, [], ['preparation_minutes_valid:sum', 'preparation_sample:sum',
            'preparation_on_time:sum', 'collection_delay_minutes:sum', 'ready_collection_minutes:sum', 'ready_collection_sample:sum', 'preparation_eligible:sum'])[0]
        duration, samples, on_time, delay, ready_duration, ready_samples, prep_eligible = totals
        timing = dict(bookings._read_group(confirmed+[('collected_count', '=', 1)], ['collection_timing'], ['__count']))
        mature_parts = [[('location_id', '=', loc.id), ('slot_id.end_datetime', '<=', str(now-timedelta(minutes=loc.grace_minutes)))] for loc in locations]
        mature = list(Domain.AND([confirmed, [('state', '!=', 'cancelled')], Domain.OR(mature_parts)]))
        eligible = bookings.search_count(mature)
        completed = bookings.search_count(mature+[('collected_count', '=', 1)])
        no_show_eligible = mature+[('preparation_sample', '=', 1), ('report_ready_at', '!=', False)]
        no_show_eligible += [('ready_before_pickup', '=', 1)]
        no_show_denominator = bookings.search_count(no_show_eligible)
        no_show_numerator = bookings.search_count(no_show_eligible+[('state', '=', 'no_show'),
            ('event_ids', 'not any', [('event_type', '=', 'no_show_recovered')])])
        slots = self.env['gt.pickup.slot'].with_context(active_test=False).search(self._domain(ranges, 'local_date'), limit=20001)
        if len(slots) > 20000:
            raise ValidationError(self.env._('Too many slots. Narrow the reporting period or location.'))
        usage = slots._usage()  # Same effective expiry and committed states as reservation engine.
        slot_rows = []
        location_usage = {}
        capacity = held = committed = unavailable = 0
        integrity = 0
        for slot in slots:
            h, c = usage.get(slot.id, (0, 0))
            location_row = location_usage.setdefault(slot.location_id.id,
                {'id': slot.location_id.id, 'name': slot.location_id.name, 'capacity': 0, 'consumed': 0})
            if slot.active:
                capacity += slot.capacity
                held += h
                committed += c
                location_row['capacity'] += slot.capacity
                location_row['consumed'] += h+c
            else:
                unavailable += 1
            invalid = h+c > slot.capacity or (not slot.active and h+c > 0) or slot.capacity <= 0
            integrity += int(invalid)
            slot_rows.append({'id': slot.id, 'label': slot.display_interval, 'location': slot.location_id.name,
                'capacity': slot.capacity, 'holds': h, 'committed': c, 'available': slot.capacity-h-c if slot.active else None,
                'percent': 100*(h+c)/slot.capacity if slot.active and slot.capacity else None,
                'future': slot.start_datetime > now,
                'full': slot.active and h+c >= slot.capacity, 'unavailable': not slot.active, 'integrity': invalid})
        for row in location_usage.values():
            row['percent'] = 100*row['consumed']/row['capacity'] if row['capacity'] else None
        trends = {}
        for loc, start, end, *_utc in ranges:
            for offset in range((end-start).days+1):
                trends.setdefault(str(start+timedelta(days=offset)), {'booked': 0, 'collected': 0, 'cancelled': 0, 'no_show': 0, 'actual': 0})
        for day, state, count in bookings._read_group(confirmed, ['pickup_date:day', 'state'], ['__count']):
            row = trends.setdefault(str(day), {'booked': 0, 'collected': 0, 'cancelled': 0, 'no_show': 0, 'actual': 0})
            row['booked'] += count
            if state in ('collected', 'cancelled', 'no_show'):
                row[state] += count
        for loc, start, end, low, high in ranges:
            activity = [('location_id', '=', loc.id), ('collected_count', '=', 1), ('collected_datetime', '>=', str(low)), ('collected_datetime', '<', str(high))]
            if employee:
                activity += [('assigned_user_id', '=', employee)]
            for stamp, count in bookings.with_context(tz=loc.timezone)._read_group(activity, ['collected_datetime:day'], ['__count']):
                key = str(stamp.date())
                if key in trends:
                    trends[key]['actual'] += count
        upcoming_domain = definitions['upcoming'][1]
        upcoming = bookings.with_context(pickup_preparation_queue=True).search(upcoming_domain, order='queue_time, name', limit=12)
        can_read_stock = self.env['stock.move'].has_access('read') and self.env['stock.quant'].has_access('read')
        summaries = []
        for b in upcoming:
            can_read_order = b.sale_order_id.has_access('read')
            summaries.append({'id': b.id, 'name': b.name,
                'order': b.sale_order_id.name if can_read_order else '',
                'customer': b.partner_id.name if can_read_order else '',
                'time': b.local_pickup_time, 'location': b.location_id.name, 'state': b.state,
                'employee': b.assigned_user_id.name or '', 'issue': bool(b.exception or b.preparation_issue or b.timing_issue),
                'stock': b.stock_readiness if can_read_stock and can_read_order else self.env._('Requires inventory access'),
                'remaining': b.time_remaining})
        workload = []
        people = employees if manager else employees.filtered(lambda u: u.id == self.env.uid)
        active_states = {(u.id, state): n for u, state, n in bookings._read_group(
            confirmed+[('state', 'in', ['booked', 'preparing', 'ready'])], ['assigned_user_id', 'state'], ['__count']) if u}
        active = {}
        for (uid, _state), count in active_states.items():
            active[uid] = active.get(uid, 0)+count
        employee_overdue = {u.id: n for u, n in bookings._read_group(
            confirmed+[('preparation_overdue', '=', True)], ['assigned_user_id'], ['__count']) if u}
        preparation = {u.id: (n, d) for u, n, d in bookings._read_group(confirmed+[('preparation_sample', '=', 1)], ['report_preparer_id'], ['__count', 'preparation_minutes_valid:sum']) if u}
        collectors = dict((u.id, n) for u, n in bookings._read_group(confirmed+[('collected_count', '=', 1)], ['collected_by_id'], ['__count']) if u)
        for person in people.sorted('id')[:100]:
            n, d = preparation.get(person.id, (0, 0))
            workload.append({'id': person.id, 'name': person.name, 'active': active.get(person.id, 0), 'prepared': n,
                'awaiting': active_states.get((person.id, 'booked'), 0), 'preparing': active_states.get((person.id, 'preparing'), 0),
                'ready': active_states.get((person.id, 'ready'), 0), 'overdue': employee_overdue.get(person.id, 0),
                'minutes': d/n if n else None, 'collected': collectors.get(person.id, 0)})
        events = self._domain(ranges, 'timestamp')
        if employee:
            events += [('booking_id.assigned_user_id', '=', employee)]
        historical = dict(self.env['gt.pickup.event']._read_group(events+[('event_type', 'in', ['no_show', 'no_show_recovered', 'verification_failed', 'credential_locked', 'credential_regenerated', 'native_handover_failed'])], ['event_type'], ['__count']))
        security = dict(self.env['gt.pickup.security.report']._read_group(cohort, ['state'], ['__count'])) if manager else {}
        return {'version': 1, 'refreshed_at': str(now), 'manager': manager, 'kpis': kpis,
            'locations': [{'id': l.id, 'name': l.name, 'timezone': l.timezone} for l in locations],
            'companies': [{'id': c.id, 'name': c.name} for c in self.env.companies],
            'employees': [{'id': u.id, 'name': u.name} for u in people[:100]],
            'preparation': {'minutes': duration/samples if samples else None, 'sample': samples,
                'on_time': on_time, 'eligible': prep_eligible, 'rate': 100*on_time/prep_eligible if prep_eligible else None},
            'collection': {'timing': timing, 'late_delay': delay/timing['late'] if timing.get('late') else None,
                'ready_minutes': ready_duration/ready_samples if ready_samples else None,
                'completed': completed, 'eligible': eligible, 'rate': 100*completed/eligible if eligible else None,
                'no_show_eligible': no_show_denominator, 'no_show_rate': 100*no_show_numerator/no_show_denominator if no_show_denominator else None},
            'utilization': {'capacity': capacity, 'holds': held, 'committed': committed,
                'available': capacity-held-committed, 'committed_percent': 100*committed/capacity if capacity else None,
                'percent': 100*(held+committed)/capacity if capacity else None, 'integrity': integrity,
                'locations': list(location_usage.values()),
                'busiest': sorted((r for r in slot_rows if not r['unavailable']), key=lambda r: (-r['committed'], r['id']))[:5],
                'upcoming_available': [r for r in slot_rows if r['future'] and r['available'] and r['available'] > 0][:5],
                'full_intervals': [r for r in slot_rows if r['full']][:10],
                'unavailable': unavailable, 'total_slots': len(slots), 'slots': slot_rows[:100]},
            'trends': [{'date': day, **row} for day, row in sorted(trends.items())],
            'notifications': dict(self.env['gt.pickup.notification']._read_group(notification, ['state'], ['__count'])),
            'history': historical if manager else {k: v for k, v in historical.items() if k.startswith('no_show')},
            'security': security,
            'workload': workload,
            'upcoming': summaries}
