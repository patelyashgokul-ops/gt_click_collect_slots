from datetime import datetime, timedelta
from psycopg2 import IntegrityError
from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from .common import PickupCase, at_time


@tagged('post_install', '-at_install')
class TestExtendedFoundation(PickupCase):
    def test_t01_native_dependencies_installed(self):
        for name in ('website_sale_collect', 'website_sale_stock', 'sale_stock', 'stock', 'delivery', 'payment', 'mail', 'portal', 'web'):
            self.assertEqual(self.env['ir.module.module'].search([('name', '=', name)]).state, 'installed')

    def test_multiple_native_warehouses(self):
        other = self.factory.location(self.factory.warehouse(code='TC2'), timezone='Asia/Kolkata', capacity=2)
        self.factory.schedule(other, opening=840, closing=900)
        order, slots = self._order_and_slots()
        other_slots = self.env['gt.pickup.slot']._generate(other)
        self.assertTrue(slots and other_slots)
        self.assertEqual(other_slots[0].capacity, 2)
        self.assertEqual(other_slots[0].start_datetime, datetime(2030, 1, 7, 8, 30))
        with self.assertRaises(ValidationError):
            self.env['gt.pickup.booking']._hold(order, other_slots[0])
        other_order = self.factory.order(other)
        booking = self.env['gt.pickup.booking']._hold(other_order, other_slots[0])
        self.assertEqual(booking.warehouse_id, other.warehouse_id)

    def test_website_applicability_and_company(self):
        website = self.factory.website()
        other = self.factory.website(name='Other website')
        self.location.website_ids = website
        slots = self.env['gt.pickup.slot']._generate(self.location)
        order = self.factory.order(self.location, website=other)
        with self.assertRaises(ValidationError):
            self.env['gt.pickup.booking']._hold(order, slots[0])
        order.website_id = website
        self.assertEqual(self.env['gt.pickup.booking']._hold(order, slots[0]).website_id, website)
        company = self.factory.company()
        foreign_website = self.factory.website(company)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.factory.location(self.factory.warehouse(code='WS2'), website_ids=[(6, 0, foreign_website.ids)])

    def test_policy_numeric_bounds(self):
        for key, value in [('slot_minutes', 0), ('slot_minutes', 17), ('capacity', 0), ('hold_minutes', 61), ('hold_minutes', 0), ('horizon_days', 0), ('horizon_days', 91), ('preparation_minutes', -1), ('cutoff_minutes', -1), ('grace_minutes', -1)]:
            with self.subTest(field=key, value=value):
                with self.assertRaises(ValidationError), self.cr.savepoint():
                    self.location.write({key: value})
        with self.assertRaises(ValueError), self.cr.savepoint():
            self.location.timezone = 'Invalid/Timezone'

    def test_multi_company_record_isolation(self):
        company = self.factory.company()
        warehouse = self.factory.warehouse(company, code='FWH')
        foreign = self.factory.location(warehouse)
        self.factory.schedule(foreign)
        foreign_env = foreign.with_company(company).env
        slots = foreign_env['gt.pickup.slot']._generate(foreign)
        order = self.factory.order(foreign)
        booking = foreign_env['gt.pickup.booking']._hold(order, slots[0])
        user = self.factory.user(manager=True, sales=True)
        for model, record in [('gt.pickup.location', foreign), ('gt.pickup.slot', slots[0]), ('gt.pickup.booking', booking), ('gt.pickup.event', booking.event_ids[0])]:
            self.assertFalse(self.env[model].with_user(user).search([('id', '=', record.id)]))
            with self.assertRaises(AccessError):
                record.with_user(user).read(['id'])
        with self.assertRaises(AccessError):
            booking.with_user(user)._cancel('Unauthorized company')

    def test_manager_service_and_wizard(self):
        user = self.factory.user(manager=True, sales=True)
        self.location.manager_id = user
        order, slots = self._order_and_slots()
        model = self.env['gt.pickup.booking'].with_user(user)
        with self.assertRaises(AccessError):
            model.create({})
        booking = model._hold(order.with_user(user), slots[0].with_user(user))
        self.assertEqual(booking.state, 'held')
        self.assertEqual(booking.event_ids[0].actor_id, user)
        self.assertEqual(booking.action_manage()['res_model'], 'gt.pickup.manage')
        wizard = self.env['gt.pickup.manage'].with_user(user).create({'booking_id': booking.id, 'operation': 'reschedule', 'destination_id': slots[1].id, 'reason': 'Customer requested later time'})
        wizard.action_apply()
        self.assertEqual(booking.slot_id, slots[1])
        self.assertEqual(booking.event_ids.filtered(lambda e: e.event_type == 'rescheduled')[0].details, 'Customer requested later time')
        wizard.write({'operation': 'cancel', 'reason': 'Customer cancelled'})
        wizard.action_apply()
        self.assertEqual(booking.state, 'cancelled')
        with self.assertRaises(AccessError):
            booking.event_ids[0].with_user(user).write({'details': 'Rewrite'})

    def test_operator_cannot_run_services_or_wizard(self):
        user = self._operator()
        self.location.operator_ids = user
        order, slots = self._order_and_slots()
        booking = self.env['gt.pickup.booking']._hold(order, slots[0])
        with self.assertRaises(AccessError):
            booking.with_user(user).action_manage()
        with self.assertRaises(AccessError):
            self.env['gt.pickup.manage'].with_user(user).create({'booking_id': booking.id, 'operation': 'cancel', 'reason': 'Forbidden'})
        with self.assertRaises(AccessError):
            booking.with_user(user)._cancel('Forbidden')
        with self.assertRaises(AccessError):
            self.env['gt.pickup.slot'].with_user(user)._generate(self.location.with_user(user))

    def test_public_and_portal_no_model_permissions(self):
        portal = self.env.ref('base.public_user')
        for name in ('gt.pickup.location', 'gt.pickup.schedule', 'gt.pickup.closure', 'gt.pickup.slot', 'gt.pickup.booking', 'gt.pickup.event'):
            with self.assertRaises(AccessError):
                self.env[name].with_user(portal).search([])
        from odoo.tests.common import new_test_user
        user = new_test_user(self.env['res.users'].with_context(no_reset_password=True).env, login='pickup_portal', groups='base.group_portal')
        with self.assertRaises(AccessError):
            self.env['gt.pickup.booking'].with_user(user).search([])

    def test_configuration_reconciliation(self):
        slots = self.env['gt.pickup.slot']._generate(self.location)
        old = slots[0]
        identity = (old.start_datetime, old.end_datetime)
        self.location.capacity = 3
        self.assertEqual(old.capacity, 3)
        self.location.slot_minutes = 60
        self.assertFalse(old.active)
        fresh = self.env['gt.pickup.slot']._generate(self.location)
        self.assertTrue(fresh)
        self.assertTrue(all(s.end_datetime-s.start_datetime == timedelta(hours=1) for s in fresh))
        self.assertEqual((old.start_datetime, old.end_datetime), identity)
        self.location.slot_minutes = 30
        self.env['gt.pickup.slot']._generate(self.location)
        self.assertTrue(old.active)
        self.assertEqual(self.env['gt.pickup.slot'].with_context(active_test=False).search_count([('location_id', '=', self.location.id), ('start_datetime', '=', identity[0]), ('end_datetime', '=', identity[1])]), 1)

    def test_reserved_closure_rejected_atomically(self):
        order, slots = self._order_and_slots()
        booking = self.env['gt.pickup.booking']._hold(order, slots[0])
        event_count = self.env['gt.pickup.event'].search_count([('location_id', '=', self.location.id)])
        with self.assertRaises(ValidationError):
            self.factory.closure(self.location, fields.Datetime.now().date())
        self.assertFalse(self.location.closure_ids)
        self.assertTrue(booking.slot_id.active)
        self.assertEqual(self.env['gt.pickup.event'].search_count([('location_id', '=', self.location.id)]), event_count)
        # An unrelated closure is permitted while retaining the reservation.
        self.factory.closure(self.location, fields.Datetime.now().date()+timedelta(days=1))
        self.assertEqual(booking.state, 'held')

    def test_reserved_schedule_changes(self):
        order, slots = self._order_and_slots()
        booking = self.env['gt.pickup.booking']._hold(order, slots[0])
        with self.assertRaises(ValidationError):
            self.schedule.opening_minute = 600
        self.assertEqual(self.schedule.opening_minute, 0)
        self.schedule.closing_minute = 1200
        self.assertTrue(booking.slot_id.active)
        with self.assertRaises(ValidationError):
            self.location.slot_minutes = 60
        self.assertEqual(self.location.slot_minutes, 30)

    def test_historical_slots_are_not_rewritten(self):
        order, slots = self._order_and_slots()
        booking = self.env['gt.pickup.booking']._hold(order, slots[0])
        booking._cancel('History fixture')
        original = (slots[0].start_datetime, slots[0].end_datetime, slots[0].capacity)
        with at_time(datetime(2030, 1, 8, 8, 1)):
            self.location.capacity = 2
        self.assertEqual((slots[0].start_datetime, slots[0].end_datetime, slots[0].capacity), original)
        with self.assertRaises(AccessError):
            slots[0].unlink()
        with self.assertRaises(AccessError):
            self.location.unlink()

    def test_sql_slot_and_order_uniqueness(self):
        order, slots = self._order_and_slots()
        slot = slots[0]
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self.cr.execute('INSERT INTO gt_pickup_slot(location_id,company_id,start_datetime,end_datetime,local_date,capacity,active) VALUES (%s,%s,%s,%s,%s,1,true)', [self.location.id, self.env.company.id, slot.start_datetime, slot.end_datetime, slot.local_date])
        booking = self.env['gt.pickup.booking']._hold(order, slot)
        booking.flush_recordset()
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self.cr.execute("INSERT INTO gt_pickup_booking(name,location_id,company_id,slot_id,sale_order_id,state,hold_expiry) VALUES ('SQL-BYPASS',%s,%s,%s,%s,'held',%s)", [self.location.id, self.env.company.id, slot.id, order.id, booking.hold_expiry])

    def test_expiry_cron_persisted_audit_and_reacquisition(self):
        self.location.capacity = 1
        order, slots = self._order_and_slots()
        booking = self.env['gt.pickup.booking']._hold(order, slots[0])
        with at_time(booking.hold_expiry+timedelta(seconds=1)):
            slots[0]._counts()
            self.assertEqual(slots[0].available_capacity, 1)
            other = self.env['gt.pickup.booking']._hold(order.copy(), slots[0])
            self.assertEqual(other.state, 'held')
            self.env['gt.pickup.booking']._cron_expire()
            self.env['gt.pickup.booking']._cron_expire()
            self.assertEqual(booking.state, 'expired')
            self.assertEqual(len(booking.event_ids.filtered(lambda e: e.event_type == 'expired')), 1)
            self.assertEqual(order.state, 'draft')

    def test_hold_extension_bound_and_release(self):
        order, slots = self._order_and_slots()
        slot = slots.filtered(lambda s: s.start_datetime.hour == 12)[0]
        booking = self.env['gt.pickup.booking']._hold(order, slot)
        started = booking.hold_started
        with at_time(started+timedelta(minutes=5)):
            booking._extend_hold()
            self.assertEqual(booking.hold_expiry, started+timedelta(minutes=15))
            events = len(booking.event_ids)
            booking._extend_hold()
            self.assertEqual(len(booking.event_ids), events)
        for minute in range(10, 60, 5):
            with at_time(started+timedelta(minutes=minute)):
                booking._extend_hold()
                self.assertLessEqual(booking.hold_expiry, started+timedelta(minutes=60))
        booking._release('Checkout abandoned')
        self.assertEqual(booking.state, 'cancelled')

    def test_booking_horizon_and_preparation_revalidated(self):
        order, slots = self._order_and_slots()
        slot = slots[0]
        self.location.preparation_minutes = 120
        with self.assertRaises(ValidationError):
            self.env['gt.pickup.booking']._hold(order, slot)
        self.location.preparation_minutes = 0
        self.location.horizon_days = 7
        later = self.env['gt.pickup.slot']._generate(self.location).filtered(lambda s: s.local_date == datetime(2030, 1, 14).date())
        self.assertTrue(later)
        self.location.horizon_days = 2
        self.assertFalse(later[0].active)
        with self.assertRaises(ValidationError):
            self.env['gt.pickup.booking']._hold(order, later[0])

    def test_exception_resolution_and_redaction(self):
        order, slots = self._order_and_slots()
        booking = self.env['gt.pickup.booking']._hold(order, slots[0])
        booking._flag_exception('Review token=secret123')
        self.assertTrue(booking.exception)
        self.assertNotIn('secret123', booking.exception_reason)
        count = len(booking.event_ids)
        booking._flag_exception('Review token=secret123')
        self.assertEqual(len(booking.event_ids), count)
        booking._resolve_exception('Capacity and eligibility reviewed')
        self.assertFalse(booking.exception)
        self.assertEqual(booking.event_ids[0].event_type, 'exception_resolved')
        self.assertEqual(order.state, 'draft')

    def test_complete_configuration_audit(self):
        self.location.instructions = 'Use the east entrance'
        self.schedule.closing_minute = 1200
        closure = self.factory.closure(self.location, fields.Datetime.now().date()+timedelta(days=1))
        closure.reason = 'Revised holiday description'
        events = self.location.event_ids
        self.assertTrue({'policy_created','schedule_created','schedule_changed','closure_created','closure_changed','configuration_changed'} <= set(events.mapped('event_type')))
        self.assertTrue(all(e.company_id == self.location.company_id and e.actor_id == self.env.user for e in events))

    def test_expired_exception_resolved_by_confirmed_replacement(self):
        order, slots = self._order_and_slots()
        old = self.env['gt.pickup.booking']._hold(order, slots[0])
        with at_time(old.hold_expiry+timedelta(seconds=1)):
            self.env['gt.pickup.booking']._cron_expire()
            old._flag_exception('Checkout completed after the original hold expired')
            with self.assertRaises(ValidationError):
                old._resolve_exception('Not yet rebooked')
            new = self.env['gt.pickup.booking']._hold(order, slots[1])
            order.action_confirm()
            new._confirm()
            old._resolve_exception('Manager confirmed a replacement pickup')
            self.assertFalse(old.exception)
            self.assertEqual(old.state, 'expired')
            self.assertEqual(new.state, 'booked')
            self.assertIn(new.name, old.event_ids[0].details)

    def test_cron_rotation_no_starvation(self):
        other = self.factory.location(self.factory.warehouse(code='ROT'))
        self.factory.schedule(other)
        # Restrict the selection to these fixtures via active company and generation times.
        ancient = datetime(1900, 1, 1)
        self.cr.execute('UPDATE gt_pickup_location SET generated_at=%s WHERE id=ANY(%s)', [ancient, (self.location | other).ids])
        (self.location | other).invalidate_recordset()
        self.env['gt.pickup.slot']._cron_generate(batch_size=1)
        self.location.invalidate_recordset(['generated_at'])
        self.assertNotEqual(self.location.generated_at, ancient)
        self.env['gt.pickup.slot']._cron_generate(batch_size=1)
        other.invalidate_recordset(['generated_at'])
        self.assertNotEqual(other.generated_at, ancient)

    def test_terminal_capacity_states_and_no_collection_bypass(self):
        order, slots = self._order_and_slots()
        booking = self.env['gt.pickup.booking']._hold(order, slots[0])
        # Seed future lifecycle states only in this rollback-only test transaction.
        for state in ('booked','preparing','ready','collected','no_show'):
            self.cr.execute('UPDATE gt_pickup_booking SET state=%s WHERE id=%s', [state, booking.id])
            booking.invalidate_recordset()
            slots[0]._counts()
            self.assertEqual(slots[0].committed_count, 1)
            with self.assertRaises(AccessError):
                booking.with_context(pickup_internal=True, skip_capacity=True).write({'state': 'collected'})
        self.assertEqual(order.state, 'draft')

    def test_order_identity_protection(self):
        order, slots = self._order_and_slots()
        self.env['gt.pickup.booking']._hold(order, slots[0])
        with self.assertRaises(ValidationError):
            order.carrier_id = False
        self.assertTrue(order.carrier_id)

    def test_preparation_change_preserves_live_holds(self):
        order, slots = self._order_and_slots()
        booking = self.env['gt.pickup.booking']._hold(order, slots[0])
        with self.assertRaises(ValidationError):
            self.location.preparation_minutes = 120
        self.assertEqual(self.location.preparation_minutes, 0)
        self.assertTrue(booking._revalidate())

    def test_import_cannot_bypass_booking_service(self):
        user = self.factory.user(manager=True, sales=True)
        result = self.env['gt.pickup.booking'].with_user(user).load(['name'], [['IMPORTED-BYPASS']])
        self.assertFalse(result.get('ids'))
        self.assertTrue(result.get('messages'))
        self.assertFalse(self.env['gt.pickup.booking'].search([('name', '=', 'IMPORTED-BYPASS')]))

    def test_overdue_is_separate_from_lifecycle(self):
        order, slots = self._order_and_slots()
        booking = self.env['gt.pickup.booking']._hold(order, slots[0])
        order.action_confirm()
        booking._confirm()
        with at_time(booking.end_datetime+timedelta(minutes=self.location.grace_minutes, seconds=1)):
            self.assertTrue(booking.overdue)
            self.assertEqual(booking.state, 'booked')
            self.assertEqual(order.state, 'sale')
            booking._cancel('Manager resolved overdue reservation')
            self.assertFalse(booking.overdue)

    def test_full_standard_nonpickup_confirmation(self):
        partner = self.env['res.partner'].create({'name': 'Standard sale customer'})
        product = self.env['product.product'].create({'name': 'Unrelated service', 'type': 'service'})
        order = self.env['sale.order'].create({'partner_id': partner.id, 'order_line': [(0, 0, {'product_id': product.id, 'product_uom_qty': 1, 'price_unit': 10})]})
        order.action_confirm()
        self.assertEqual(order.state, 'sale')
        self.assertFalse(self.env['gt.pickup.booking'].search([('sale_order_id', '=', order.id)]))

    def test_generation_bounded_and_grouped_counts(self):
        self.location.write({'slot_minutes': 5, 'horizon_days': 90})
        model = self.env['gt.pickup.slot']
        first = model._generate(self.location)
        self.assertEqual(len(first), 1000)
        second = model._generate(self.location)
        self.assertEqual(len(second), 2000)
        second.flush_recordset()
        self.env['gt.pickup.booking'].flush_model()
        second.invalidate_recordset()
        before = self.cr.sql_log_count
        second._counts()
        self.assertLessEqual(self.cr.sql_log_count-before, 4, 'Capacity display must not query separately for every slot.')
        self.assertEqual(sum(second.mapped('available_capacity')), 2000*self.location.capacity)
