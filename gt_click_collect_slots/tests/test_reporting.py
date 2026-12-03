"""Deterministic reporting computations and real access rules. T261-T340 mapping in .test."""
from datetime import datetime, timedelta, date
import json
from unittest.mock import patch
import pytz

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import new_test_user
from .common import PickupCase, at_time
from .preparation_common import preparation_fixture


@tagged('post_install', '-at_install')
class TestReporting(PickupCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.employee = cls.factory.user(login='report_store_a', sales=True)
        cls.manager = cls.factory.user(login='report_manager', manager=True, sales=True)
        cls.other = cls.factory.user(login='report_store_b', sales=True)
        cls.employee.group_ids += cls.env.ref('stock.group_stock_user')
        for user in cls.employee | cls.manager:
            user.group_ids += cls.env.ref('base.group_allow_export')
        cls.location.write({'operator_ids': [(6, 0, cls.employee.ids)], 'manager_id': cls.manager.id})
        cls.other_location = cls.factory.location(cls.factory.warehouse(code='RPB'))
        cls.other_location.operator_ids = cls.other
        cls.factory.schedule(cls.other_location)
        cls.slots = cls.env['gt.pickup.slot']._generate(cls.location)
        cls.service = cls.env['gt.pickup.dashboard'].with_user(cls.manager)

    def data(self, **filters):
        return self.service.get_dashboard(dict({'location_id': self.location.id}, **filters))

    def booking(self, state='booked', slot=None, **values):
        order = self.factory.order(self.location)
        booking = self.env['gt.pickup.booking']._hold(order, slot or self.slots[0])
        if state != 'held':
            booking._op_write({'state': state, 'booked_datetime': fields.Datetime.now()})
        if values:
            booking._op_write(values)
        return booking

    def test_t261_action_registration_and_menus(self):
        self.assertEqual(self.env.ref('gt_click_collect_slots.action_dashboard').tag, 'gt_pickup_dashboard')
        self.assertTrue(self.env.ref('gt_click_collect_slots.menu_dashboard').action)
        for name in ('booking_analysis', 'preparation_analysis', 'collection_analysis', 'employee_analysis', 'slot_analysis', 'notification_analysis', 'exception_analysis'):
            self.assertIn('pivot', self.env.ref('gt_click_collect_slots.'+name).view_mode)

    def test_t262_t264_default_today(self):
        self.booking()
        data = self.data()
        self.assertEqual(data['kpis']['total'], 1)
        self.assertEqual(data['trends'][0]['date'], '2030-01-07')
        self.assertEqual(self.service.get_dashboard({'period': 'tomorrow'})['kpis']['total'], 0)

    def test_t263_t331_t332_t333_role_rejection(self):
        users = [new_test_user(self.env, login='report_internal', groups='base.group_user'),
                 new_test_user(self.env, login='report_portal', groups='base.group_portal'),
                 self.env.ref('base.public_user')]
        for user in users:
            with self.subTest(user=user.login), self.assertRaises(AccessError):
                self.service.with_user(user).get_dashboard({})
            with self.assertRaises(AccessError):
                self.service.with_user(user).open_metric('total', {})

    def test_t265_custom_range(self):
        for filters in ({'date_from': 'bad', 'date_to': '2030-01-07'},
                        {'date_from': '2030-01-08', 'date_to': '2030-01-07'},
                        {'date_from': '2020-01-01', 'date_to': '2030-01-07'}, {}):
            with self.subTest(filters=filters), self.assertRaises(ValidationError):
                self.data(period='custom', **filters)
        with self.assertRaises(ValidationError):
            self.data(period='custom', date_from='9999-12-31', date_to='9999-12-31')
        self.assertEqual(len(self.data(period='custom', date_from='2030-01-01', date_to='2030-01-07')['trends']), 7)
        for filters in ({'domain': []}, {'period': 'invalid'}, {'location_id': '1'}, {'company_id': True}):
            with self.assertRaises(ValidationError):
                self.service.get_dashboard(filters)

    def test_t266_t267_t268_filter_authorization(self):
        with self.assertRaises(AccessError):
            self.service.get_dashboard({'company_id': 999999})
        with self.assertRaises(AccessError):
            self.service.get_dashboard({'location_id': self.other_location.id})
        with self.assertRaises(AccessError):
            self.data(employee_id=self.other.id)
        with self.assertRaises(AccessError):
            self.service.with_user(self.employee).get_dashboard({'employee_id': self.manager.id})
        self.assertEqual(self.data(employee_id=self.employee.id)['kpis']['total'], 0)

    def test_t269_t270_local_boundaries(self):
        self.location.timezone = 'Asia/Kolkata'
        self.other_location.write({'timezone': 'America/Los_Angeles', 'manager_id': self.manager.id})
        with at_time(datetime(2030, 1, 7, 1)):
            *_, ranges = self.service._scope({})
            bounds = {l.id: (a, b, c, d) for l, a, b, c, d in ranges}
            self.assertEqual(str(bounds[self.location.id][0]), '2030-01-07')
            self.assertEqual(bounds[self.location.id][2], datetime(2030, 1, 6, 18, 30))
            self.assertEqual(str(bounds[self.other_location.id][0]), '2030-01-06')
            self.assertEqual(bounds[self.other_location.id][3], datetime(2030, 1, 7, 8))
            data = self.service.get_dashboard({})
            self.assertEqual([r['date'] for r in data['trends']], ['2030-01-06', '2030-01-07'])

    def test_t269_dst_and_skipped_local_dates(self):
        tz = pytz.timezone('America/New_York')
        self.assertEqual(self.service._midnight(tz, date(2030, 3, 11))-self.service._midnight(tz, date(2030, 3, 10)), timedelta(hours=23))
        self.assertEqual(self.service._midnight(tz, date(2030, 11, 4))-self.service._midnight(tz, date(2030, 11, 3)), timedelta(hours=25))
        samoa = pytz.timezone('Pacific/Apia')
        self.assertEqual(self.service._midnight(samoa, date(2011, 12, 30)), self.service._midnight(samoa, date(2011, 12, 31)))

    def test_t271_t272_t273_t274_t275_lifecycle_and_drilldown(self):
        for i, state in enumerate(('booked', 'preparing', 'ready', 'collected', 'cancelled', 'no_show')):
            self.booking(state, self.slots[i], collection_verified=state == 'collected',
                collected_datetime=fields.Datetime.now() if state == 'collected' else False)
        data = self.data()
        self.assertEqual(data['kpis']['total'], 6)
        for metric in ('awaiting', 'preparing', 'ready', 'collected', 'cancelled', 'no_show'):
            self.assertEqual(data['kpis'][metric], 1)
        for metric, count in data['kpis'].items():
            action = self.service.open_metric(metric, {'location_id': self.location.id})
            self.assertEqual(self.env[action['res_model']].with_user(self.manager).search_count(action['domain']), count, metric)

    def test_t276_t277_hold_expiry(self):
        booking = self.booking('held')
        self.assertEqual(self.data()['kpis']['holds'], 1)
        with at_time(booking.hold_expiry+timedelta(seconds=1)):
            self.assertEqual(self.data()['kpis']['holds'], 0)
            self.assertEqual(self.data()['utilization']['holds'], 0)

    def test_t278_t279_t280_overlapping_indicators(self):
        b = self.booking('preparing', exception=True)
        with at_time(b.end_datetime+timedelta(hours=1)):
            data = self.data()['kpis']
            self.assertEqual(data['total'], 1)
            self.assertEqual(data['overdue'], 1)
            self.assertEqual(data['exceptions'], 1)
            self.assertEqual(data['unassigned'], 1)
            self.assertEqual(data['prep_overdue'], 1)

    def test_t281_t282_t283_slot_engine(self):
        slot = self.slots[0]
        # Different orders consume one capacity unit each.
        self.location.capacity = 10
        slot = self.env['gt.pickup.slot']._generate(self.location)[0]
        for _ in range(5):
            self.booking(slot=slot)
        for _ in range(2):
            self.booking('held', slot=slot)
        row = next(r for r in self.data()['utilization']['slots'] if r['id'] == slot.id)
        self.assertEqual((row['capacity'], row['holds'], row['committed'], row['available'], row['percent']), (10, 2, 5, 3, 70))

    def test_t284_weighted_utilization(self):
        # Isolate two configured intervals: 5/5 and 5/15 consumed.
        from odoo.addons.gt_click_collect_slots.models.booking import Slot
        slots = self.slots[:2]
        super(Slot, self.slots-slots).write({'active': False})
        super(Slot, slots[1]).write({'capacity': 15})
        for slot in slots:
            for _ in range(5):
                self.booking(slot=slot)
        result = self.data()['utilization']
        self.assertEqual(result['capacity'], 20)
        self.assertEqual(result['percent'], 50)

    def test_t285_t286_full_and_closed(self):
        for _ in range(5):
            self.booking()
        data = self.data()['utilization']
        self.assertTrue(data['slots'][0]['full'])
        self.assertEqual(data['slots'][0]['available'], 0)
        self.assertIsNone(self.service.get_dashboard({'location_id': self.location.id, 'period': 'tomorrow'})['utilization']['percent'])

    def test_t287_historical_capacity(self):
        b = self.booking()
        capacity = b.slot_id.capacity
        with at_time(b.end_datetime+timedelta(hours=1)):
            self.location.capacity = 20
            self.assertEqual(self.data()['utilization']['slots'][0]['capacity'], capacity)

    def test_t285_closed_slot_zero_denominator(self):
        self.factory.closure(self.location, date(2030, 1, 7))
        data = self.data()['utilization']
        self.assertEqual(data['capacity'], 0)
        self.assertIsNone(data['percent'])
        self.assertTrue(all(s['unavailable'] for s in data['slots']))
        self.assertEqual(self.env['gt.pickup.slot.report'].with_user(self.manager)._read_group(
            [('location_id', '=', self.location.id)], [], ['capacity:sum'])[0][0], 0)

    def test_t288_t289_t290_trend_dimensions(self):
        b = self.booking('collected', collection_verified=True, collected_datetime=datetime(2030, 1, 8, 10))
        data = self.data(period='custom', date_from='2030-01-07', date_to='2030-01-09')
        self.assertEqual([r['booked'] for r in data['trends']], [1, 0, 0])
        self.assertEqual([r['collected'] for r in data['trends']], [1, 0, 0])
        self.assertEqual([r['actual'] for r in data['trends']], [0, 1, 0])

    def test_t291_t292_t294_duration_samples(self):
        for i, minutes in enumerate((10, 20, 30)):
            b = self.booking('ready', self.slots[i])
            ready = b.preparation_deadline
            b._op_write({'report_cycle_start': ready-timedelta(minutes=minutes), 'report_ready_at': ready, 'report_deadline': ready})
        self.booking('ready', self.slots[4])
        data = self.data()['preparation']
        self.assertEqual((data['minutes'], data['sample'], data['rate'], data['on_time']), (20, 3, 100, 3))

    def test_t293_repeated_cycle_and_invalid_timestamps(self):
        b = self.booking('preparing')
        b._event('preparation_started', 'booked', 'preparing')
        with at_time(fields.Datetime.now()+timedelta(minutes=10)):
            b._event('ready', 'preparing', 'ready')
            self.assertEqual(b.preparation_minutes_valid, 10)
            b._event('readiness_invalidated', 'ready', 'preparing')
            self.assertEqual(b.preparation_sample, 0)
            self.assertFalse(b.report_ready_at)
        with at_time(fields.Datetime.now()+timedelta(minutes=30)):
            b._event('ready', 'preparing', 'ready')
        self.assertEqual(b.preparation_minutes_valid, 20)
        b._op_write({'report_cycle_start': b.report_ready_at+timedelta(minutes=1)})
        self.assertEqual(b.preparation_sample, 0)

    def test_t296_t297_t298_t299_t300_collection_intervals(self):
        slot = self.slots[0]
        for offset, label, delay in ((-5, 'early', 0), (15, 'on_time', 0), (45, 'late', 15)):
            b = self.booking('collected', slot, collection_verified=True,
                collected_datetime=slot.start_datetime+timedelta(minutes=offset),
                report_cycle_start=slot.start_datetime-timedelta(hours=2), report_ready_at=slot.start_datetime-timedelta(hours=1))
            self.assertEqual(b.collection_timing, label)
            self.assertEqual(b.collection_delay_minutes, delay)
            self.assertEqual(b.ready_collection_minutes, 60+offset)
        self.assertEqual(self.data()['collection']['late_delay'], 15)

    def test_t301_t302_t303_mature_cohort(self):
        b = self.booking('collected', collection_verified=True, collected_datetime=self.slots[0].start_datetime)
        self.booking('ready', self.slots[1])
        self.booking('cancelled', self.slots[2])
        self.booking('booked', self.slots[-1])
        self.assertIsNone(self.data()['collection']['rate'])
        with at_time(self.slots[2].end_datetime+timedelta(minutes=self.location.grace_minutes+1)):
            result = self.data()['collection']
            self.assertEqual((result['eligible'], result['completed'], result['rate']), (2, 1, 50))

    def test_t304_t305_t306_t307_history_and_retailer_delay(self):
        b = self.booking('no_show')
        b._event('no_show', 'ready', 'no_show')
        self.assertEqual(self.data()['kpis']['no_show'], 1)
        b._event('no_show_recovered', 'no_show', 'no_show')
        with at_time(b.end_datetime+timedelta(hours=1)):
            data = self.data()
            self.assertEqual(data['kpis']['no_show'], 0)
            self.assertEqual(data['history']['no_show'], 1)
            self.assertEqual(data['history']['no_show_recovered'], 1)
            self.assertIsNone(data['collection']['no_show_rate'])

    def test_t308_t309_t310_actor_attribution(self):
        b = self.booking('ready', assigned_user_id=self.employee.id, report_preparer_id=self.manager.id,
            report_cycle_start=datetime(2030, 1, 7, 7), report_ready_at=datetime(2030, 1, 7, 7, 20))
        people = {r['id']: r for r in self.data()['workload']}
        self.assertEqual(people[self.employee.id]['active'], 1)
        self.assertEqual(people[self.manager.id]['prepared'], 1)
        self.assertEqual(people[self.employee.id]['prepared'], 0)
        b._op_write({'assigned_user_id': self.manager.id})
        people = {r['id']: r for r in self.data()['workload']}
        self.assertEqual(people[self.manager.id]['prepared'], 1)
        self.assertEqual(people[self.manager.id]['active'], 1)
        own = self.service.with_user(self.employee).get_dashboard({})['workload']
        self.assertEqual([r['id'] for r in own], [self.employee.id])

    def test_t311_t312_t313_exception_deduplication(self):
        b = self.booking(exception=True)
        self.assertEqual(b.issue_age_label, 'N/A')
        b._op_write({'issue_since': fields.Datetime.now()-timedelta(hours=2)})
        self.assertEqual(b.issue_age_label, '2.0 hours')
        for _ in range(3):
            b._event('exception', b.state, b.state)
        self.assertEqual(self.data()['kpis']['exceptions'], 1)
        b._op_write({'exception': False})
        b._event('exception_resolved', b.state, b.state)
        self.assertEqual(self.data()['kpis']['exceptions'], 0)
        self.assertFalse(b.issue_age_label)
        self.assertEqual(len(b.event_ids.filtered(lambda e: e.event_type == 'exception')), 3)

    def test_t279_scheduling_issues_without_confirmed_booking(self):
        b = self.booking('held')
        b._op_write({'state': 'expired'})
        b.sale_order_id._gt_exception('Expired reservation requires scheduling review')
        unbooked = self.factory.order(self.location)
        unbooked._gt_exception('Native order requires scheduling review')
        data = self.data()
        self.assertEqual(data['kpis']['total'], 0)
        self.assertEqual(data['kpis']['exceptions'], 1)
        self.assertEqual(data['kpis']['scheduling_issues'], 2)
        action = self.service.open_metric('scheduling_issues', {'location_id': self.location.id})
        self.assertEqual(self.env['sale.order'].with_user(self.manager).search_count(action['domain']), 2)
        with self.assertRaises(AccessError):
            unbooked.with_user(self.manager).write({'gt_pickup_exception_location_id': self.location.id})
        unbooked._gt_metadata({'gt_pickup_exception': False})
        self.assertFalse(unbooked.gt_pickup_exception_location_id)
        self.assertEqual(self.data()['kpis']['scheduling_issues'], 1)

    def test_t314_t315_logical_notifications(self):
        b = self.booking()
        event = self.env['gt.pickup.notification']._queue(b, 'booking', 'report-key')
        self.env['gt.pickup.notification']._queue(b, 'booking', 'report-key')
        event._update({'state': 'failed', 'created_at': fields.Datetime.now()})
        data = self.data()
        self.assertEqual(data['kpis']['failures'], 1)
        self.assertEqual(data['notifications'], {'failed': 1})

    def test_t316_t317_t318_safe_collection_integration(self):
        b, line, slots = preparation_fixture(self.env)
        b.location_id.write({'operator_ids': [(6, 0, self.employee.ids)], 'manager_id': self.manager.id})
        b = b.with_user(self.employee)
        b.action_claim(); b.action_start_preparation(); b.action_complete_checks()
        with patch('odoo.addons.gt_click_collect_slots.models.collection.secrets.randbelow', return_value=5821):
            b.action_mark_ready()
        credential = b._current_credential()
        with self.assertRaises(AccessError):
            credential.with_user(self.manager).export_data(['digest'])
        payload = json.dumps(self.service.get_dashboard({'location_id': b.location_id.id}))
        self.assertNotIn(credential.digest, payload)
        for field in ('digest', 'salt', 'body_html', 'access_token', 'mail_id'):
            self.assertNotIn('"'+field+'"', payload)
        self.assertEqual(b.preparation_sample, 1)
        saved = (credential.issued_at, credential.expires_at)
        self.env.cr.execute("SELECT timezone('UTC', statement_timestamp())")
        database_now = self.env.cr.fetchone()[0]
        credential._update({'issued_at': database_now-timedelta(days=1), 'expires_at': database_now-timedelta(seconds=1)})
        self.assertEqual(self.service.get_dashboard({'location_id': b.location_id.id})['security'], {'expired': 1})
        credential._update({'state': 'locked'})
        self.assertEqual(self.service.get_dashboard({'location_id': b.location_id.id})['security'], {'locked': 1})
        credential._update({'state': 'active', 'issued_at': saved[0], 'expires_at': saved[1]})
        self.assertFalse(b._collect('005821'))
        result = self.service.get_dashboard({'location_id': b.location_id.id})
        self.assertEqual(result['kpis']['collected'], 1)
        self.assertEqual(line.move_ids.state, 'done')
        self.assertEqual(result['security'], {'consumed': 1})
        with self.assertRaises(AccessError):
            self.env['gt.pickup.security.report'].with_user(self.employee).search_count([])

    def test_t319_t320_drilldown_filters(self):
        self.booking('preparing', assigned_user_id=self.employee.id)
        for employee, expected in ((self.employee.id, 1), (self.manager.id, 0)):
            filters = {'employee_id': employee, 'location_id': self.location.id, 'period': 'today'}
            data = self.service.get_dashboard(filters)
            action = self.service.open_metric('preparing', filters)
            self.assertEqual(self.env[action['res_model']].with_user(self.manager).search_count(action['domain']), expected)
            self.assertEqual(data['kpis']['preparing'], expected)
        with self.assertRaises(ValidationError):
            self.service.open_metric('__arbitrary_model', {})

    def test_t321_t322_upcoming_bounded_and_ordered(self):
        for slot in self.slots[:20]:
            self.booking(slot=slot)
        rows = self.data()['upcoming']
        self.assertEqual(len(rows), 12)
        self.assertEqual(rows[0]['id'], self.env['gt.pickup.booking'].search([('location_id', '=', self.location.id)], order='queue_time, name', limit=1).id)
        self.assertLessEqual(len(self.data()['utilization']['slots']), 100)

    def test_t323_t324_t325_native_view_loading(self):
        for model, names in [('gt.pickup.booking', ('report_booking_list', 'report_booking_pivot', 'report_booking_graph')),
                             ('gt.pickup.slot.report', ('report_slot_list', 'report_slot_pivot', 'report_slot_graph'))]:
            for name, kind in zip(names, ('list', 'pivot', 'graph')):
                result = self.env[model].with_user(self.manager).get_view(self.env.ref('gt_click_collect_slots.'+name).id, kind)
                self.assertIn(kind, result['arch'])
        notification = self.env['gt.pickup.notification']
        view = self.env.ref('gt_click_collect_slots.notification_list')
        self.assertNotIn('name="action_retry"', notification.with_user(self.employee).get_view(view.id, 'list')['arch'])
        self.assertIn('name="action_retry"', notification.with_user(self.manager).get_view(view.id, 'list')['arch'])

    def test_t326_t327_export_and_read_only(self):
        b = self.booking()
        exported = b.with_user(self.manager).export_data(['name', 'pickup_date', 'preparation_sample'])
        self.assertEqual(exported['datas'][0][0], b.name)
        self.assertNotIn('digest', b.with_user(self.manager).fields_get())
        b.sale_order_id._portal_ensure_token()
        for field in ('sale_order_id/access_token', 'sale_order_id/access_token@en_US',
                      'notification_ids/mail_id/body_html'):
            with self.assertRaises(AccessError):
                b.with_user(self.manager).export_data([field])
        for model, field in (
                ('gt.pickup.notification', 'booking_id/sale_order_id/access_token'),
                ('gt.pickup.slot.report', 'slot_id/booking_ids/sale_order_id/access_token'),
                ('gt.pickup.event', 'booking_id/sale_order_id/access_token'),
                ('gt.pickup.security.report', 'booking_id/sale_order_id/access_token')):
            with self.assertRaises(AccessError):
                self.env[model].with_user(self.manager).export_data([field])
        self.assertFalse(self.env['gt.pickup.otp'].with_user(self.manager).has_access('read'))
        report = self.env['gt.pickup.slot.report'].with_user(self.employee).search([('slot_id', '=', b.slot_id.id)])
        self.assertEqual(report.committed_count, 1)
        self.assertEqual(report.export_data(['committed_count'])['datas'][0][0], 1)
        with self.assertRaises(AccessError):
            report.write({'capacity': 99})
        with self.assertRaises(AccessError):
            report.init()
        with self.assertRaises(AccessError):
            self.env['gt.pickup.security.report'].with_user(self.manager).init()

    def test_t328_t329_t330_scope_and_aggregate_isolation(self):
        self.booking()
        other_order = self.factory.order(self.other_location)
        other_slot = self.env['gt.pickup.slot']._generate(self.other_location)[0]
        self.env['gt.pickup.booking']._hold(other_order, other_slot)._op_write({'state': 'booked', 'booked_datetime': fields.Datetime.now()})
        for user in self.employee | self.other:
            result = self.service.with_user(user).get_dashboard({})
            self.assertEqual(result['kpis']['total'], 1)
            self.assertEqual(len(result['locations']), 1)
            visible = self.env['gt.pickup.slot.report'].with_user(user)._read_group([], [], ['committed_count:sum'])[0][0]
            self.assertEqual(visible, 1)
        company = self.factory.company('Reporting isolated company')
        foreign = self.factory.location(self.factory.warehouse(company, code='RPC'))
        with self.assertRaises(AccessError):
            self.service.get_dashboard({'location_id': foreign.id})
        with self.assertRaises(AccessError):
            self.service.with_context(allowed_company_ids=[company.id]).get_dashboard({})

    def test_t334_empty_data(self):
        data = self.data()
        self.assertEqual(data['kpis']['total'], 0)
        self.assertEqual(data['upcoming'], [])
        self.assertEqual(data['trends'][0]['booked'], 0)
        self.assertIsNone(data['preparation']['rate'])
        self.assertIsNone(data['collection']['rate'])

    def test_dashboard_without_native_inventory_grants(self):
        user = self.factory.user(login='report_operations_only')
        self.location.operator_ids += user
        self.booking()
        result = self.service.with_user(user).get_dashboard({'location_id': self.location.id})
        self.assertEqual(result['kpis']['total'], 1)
        self.assertEqual(result['upcoming'][0]['stock'], 'Requires inventory access')

    def test_t340_rescheduling_dimensions(self):
        b = self.booking()
        old = b.slot_id
        b._op_write({'slot_id': self.slots[3].id})
        b._event('rescheduled', 'booked', 'booked', old_slot=old)
        self.assertEqual(self.data()['kpis']['total'], 1)
        event = self.env['gt.pickup.event'].search([('booking_id', '=', b.id), ('event_type', '=', 'rescheduled')], limit=1)
        self.assertEqual(event.previous_slot_id, old)
        self.assertEqual(event.new_slot_id, b.slot_id)

    def test_t340_native_reschedule_changes_only_current_cohort(self):
        b, _line, slots = preparation_fixture(self.env)
        b.location_id.manager_id = self.manager
        old = b.slot_id
        destination = slots.filtered(lambda s: s.local_date > old.local_date)[0]
        b.with_user(self.manager)._reschedule(destination, reason='Customer requested tomorrow')
        filters = {'location_id': b.location_id.id, 'period': 'custom',
            'date_from': str(old.local_date), 'date_to': str(old.local_date)}
        self.assertEqual(self.service.get_dashboard(filters)['kpis']['total'], 0)
        filters.update(date_from=str(destination.local_date), date_to=str(destination.local_date))
        self.assertEqual(self.service.get_dashboard(filters)['kpis']['total'], 1)
        event = self.env['gt.pickup.event'].search([('booking_id', '=', b.id), ('event_type', '=', 'rescheduled')], limit=1)
        self.assertEqual(event.previous_slot_id, old)

    def test_t328_allowed_company_switching(self):
        self.booking()
        company = self.factory.company('Allowed report company')
        self.manager.company_ids += company
        location = self.factory.location(self.factory.warehouse(company, code='RPS'), manager_id=self.manager.id)
        self.factory.schedule(location)
        order = self.factory.order(location)
        slot = self.env['gt.pickup.slot'].with_company(company)._generate(location)[0]
        self.env['gt.pickup.booking'].with_company(company)._hold(order, slot)._op_write({
            'state': 'booked', 'booked_datetime': fields.Datetime.now()})
        both = self.service.with_context(allowed_company_ids=[self.env.company.id, company.id])
        self.assertEqual(both.get_dashboard({})['kpis']['total'], 2)
        self.assertEqual(both.get_dashboard({'company_id': company.id})['kpis']['total'], 1)
        foreign = self.service.with_context(allowed_company_ids=company.ids)
        self.assertEqual(foreign.get_dashboard({})['kpis']['total'], 1)
        self.assertEqual([r['id'] for r in foreign.get_dashboard({})['locations']], location.ids)
