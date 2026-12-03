from datetime import timedelta
from unittest.mock import patch
from odoo import fields
from odoo.tests import TransactionCase, tagged
from odoo.exceptions import AccessError, ValidationError


@tagged('post_install', '-at_install')
class TestFoundation(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        warehouse = cls.env['stock.warehouse'].create({'name': 'Pickup test warehouse', 'code': 'TCC', 'company_id': cls.env.company.id})
        cls.location = cls.env['gt.pickup.location'].create({
            'name': 'Test pickup', 'warehouse_id': warehouse.id,
            'company_id': cls.env.company.id, 'preparation_minutes': 0, 'horizon_days': 2,
        })
        cls.schedule = cls.env['gt.pickup.schedule'].create({
            'location_id': cls.location.id, 'weekday': str(fields.Datetime.now().weekday()),
            'opening_minute': 0, 'closing_minute': 1440,
        })

    def test_t02_valid_location(self):
        self.assertEqual(self.location.capacity, 5)

    def test_t05_valid_schedule(self):
        self.assertEqual(self.schedule.closing_minute, 1440)

    def test_t06_overlap_rejected(self):
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.schedule.copy()

    def test_t12_generation_idempotent(self):
        model = self.env['gt.pickup.slot']
        first = model._generate(self.location)
        self.assertTrue(first)
        self.assertEqual(first, model._generate(self.location))

    def test_t14_slot_boundaries(self):
        for slot in self.env['gt.pickup.slot']._generate(self.location):
            self.assertEqual(slot.end_datetime-slot.start_datetime, timedelta(minutes=30))

    def test_t15_preparation(self):
        self.location.preparation_minutes = 120
        for slot in self.env['gt.pickup.slot']._generate(self.location):
            self.assertGreaterEqual(slot.start_datetime, fields.Datetime.now()+timedelta(minutes=119))

    def test_t16_horizon(self):
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.location.horizon_days = 91

    def test_t33_direct_orm(self):
        with self.assertRaises(AccessError):
            self.env['gt.pickup.booking'].create({})
        with self.assertRaises(AccessError):
            self.env['gt.pickup.slot'].create({})

    def test_t37_immutable_event(self):
        event = self.env['gt.pickup.event']._append({'company_id': self.env.company.id, 'location_id': self.location.id, 'event_type': 'test'})
        with self.assertRaises(AccessError):
            event.write({'details': 'altered'})
        with self.assertRaises(AccessError):
            event.unlink()

    def test_t38_cron_idempotent(self):
        self.env['gt.pickup.slot']._cron_generate()
        count = self.env['gt.pickup.slot'].search_count([])
        self.env['gt.pickup.slot']._cron_generate()
        self.assertEqual(count, self.env['gt.pickup.slot'].search_count([]))

    def test_t39_collection_blocked(self):
        self.assertNotIn('action_collect', dir(self.env['gt.pickup.booking']))

    def test_t40_standard_sales_unaffected(self):
        partner = self.env['res.partner'].create({'name': 'Standard customer'})
        order = self.env['sale.order'].create({'partner_id': partner.id})
        self.assertEqual(order.state, 'draft')
        self.assertFalse(self.env['gt.pickup.booking'].search([('sale_order_id', '=', order.id)]))

    def _order_and_slots(self):
        product = self.env['product.product'].create({'name': 'Pickup service', 'type': 'service'})
        carrier = self.env['delivery.carrier'].create({'name': 'Test pickup', 'delivery_type': 'in_store', 'product_id': product.id, 'company_id': self.env.company.id})
        carrier.warehouse_ids = self.location.warehouse_id
        partner = self.env['res.partner'].create({'name': 'Pickup customer', 'pickup_location_data': {'id': self.location.warehouse_id.id}, 'pickup_delivery_method_id': carrier.id})
        order = self.env['sale.order'].create({'partner_id': partner.id, 'partner_shipping_id': partner.id, 'carrier_id': carrier.id, 'warehouse_id': self.location.warehouse_id.id})
        slots = self.env['gt.pickup.slot']._generate(self.location)
        return order, slots

    def test_t17_reservation(self):
        order, slots = self._order_and_slots()
        booking = self.env['gt.pickup.booking']._hold(order, slots[0])
        self.assertEqual(booking.state, 'held')
        self.assertEqual(slots[0].held_count, 1)

    def test_t18_full_slot(self):
        self.location.capacity = 1
        order, slots = self._order_and_slots()
        self.env['gt.pickup.booking']._hold(order, slots[0])
        second = order.copy()
        with self.assertRaises(ValidationError):
            self.env['gt.pickup.booking']._hold(second, slots[0])

    def test_t21_expired_capacity(self):
        order, slots = self._order_and_slots()
        booking = self.env['gt.pickup.booking']._hold(order, slots[0])
        with patch('odoo.addons.gt_click_collect_slots.models.booking.fields.Datetime.now', return_value=booking.hold_expiry+timedelta(seconds=1)):
            slots[0]._counts()
            self.assertEqual(slots[0].held_count, 0)

    def test_t22_idempotent_hold(self):
        order, slots = self._order_and_slots()
        model = self.env['gt.pickup.booking']
        booking = model._hold(order, slots[0])
        self.assertEqual(booking, model._hold(order, slots[0]))
        self.assertEqual(len(booking.event_ids), 1)

    def test_t24_expired_confirmation(self):
        order, slots = self._order_and_slots()
        booking = self.env['gt.pickup.booking']._hold(order, slots[0])
        with patch('odoo.addons.gt_click_collect_slots.models.booking.fields.Datetime.now', return_value=booking.hold_expiry+timedelta(seconds=1)):
            with self.assertRaises(ValidationError):
                booking._confirm()

    def test_t25_reschedule(self):
        order, slots = self._order_and_slots()
        booking = self.env['gt.pickup.booking']._hold(order, slots[0])
        self.location.cutoff_minutes = 0
        booking._reschedule(slots[1])
        self.assertEqual(booking.slot_id, slots[1])
        slots[0]._counts()
        self.assertEqual(slots[0].held_count, 0)

    def test_t28_cancellation(self):
        order, slots = self._order_and_slots()
        booking = self.env['gt.pickup.booking']._hold(order, slots[0])
        booking._cancel('Customer request')
        slots[0]._counts()
        self.assertEqual(slots[0].held_count, 0)

    def test_t29_cancellation_idempotent(self):
        order, slots = self._order_and_slots()
        booking = self.env['gt.pickup.booking']._hold(order, slots[0])
        booking._cancel('Customer request')
        count = len(booking.event_ids)
        booking._cancel('Customer request')
        self.assertEqual(len(booking.event_ids), count)

    def test_t30_capacity_reduction(self):
        order, slots = self._order_and_slots()
        self.env['gt.pickup.booking']._hold(order, slots[0])
        with self.assertRaises(ValidationError):
            self.location.capacity = 1

    def test_t31_policy_protected(self):
        order, slots = self._order_and_slots()
        self.env['gt.pickup.booking']._hold(order, slots[0])
        with self.assertRaises(ValidationError):
            self.location.timezone = 'Asia/Kolkata'

    def test_t32_state_transition(self):
        order, slots = self._order_and_slots()
        booking = self.env['gt.pickup.booking']._hold(order, slots[0])
        with self.assertRaises(AccessError):
            booking.state = 'collected'

    def test_t03_company_mismatch(self):
        company = self.env['res.company'].create({'name': 'Other pickup company'})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.location.company_id = company

    def test_t04_duplicate_policy(self):
        from psycopg2 import IntegrityError
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self.location.copy()

    def test_t07_lunch_break(self):
        self.schedule.write({'opening_minute': 0, 'closing_minute': 720})
        self.schedule.copy({'opening_minute': 780, 'closing_minute': 1440})
        for slot in self.env['gt.pickup.slot']._generate(self.location):
            self.assertFalse(slot.start_datetime.hour == 12)

    def test_t08_holiday(self):
        self.env['gt.pickup.closure'].create({'location_id': self.location.id, 'date_from': fields.Date.today(), 'date_to': fields.Date.today(), 'reason': 'Holiday'})
        self.assertFalse(self.env['gt.pickup.slot']._generate(self.location))

    def test_t09_partial_closure(self):
        self.env['gt.pickup.closure'].create({'location_id': self.location.id, 'date_from': fields.Date.today(), 'date_to': fields.Date.today(), 'reason': 'Lunch', 'partial': True, 'opening_minute': 0, 'closing_minute': 720})
        for slot in self.env['gt.pickup.slot']._generate(self.location):
            self.assertGreaterEqual(slot.start_datetime.hour, 12)

    def test_t10_timezone(self):
        self.location.timezone = 'Asia/Kolkata'
        for slot in self.env['gt.pickup.slot']._generate(self.location):
            self.assertIn(slot.start_datetime.minute, (0, 30))

    def test_t11_dst(self):
        self.location.timezone = 'America/New_York'
        self.schedule.weekday = '6'
        from datetime import datetime
        for now in (datetime(2027, 3, 14), datetime(2027, 11, 7)):
            with patch('odoo.addons.gt_click_collect_slots.models.booking.fields.Datetime.now', return_value=now):
                slots = self.env['gt.pickup.slot']._generate(self.location)
                self.assertTrue(slots)
                import pytz
                local_hours = [pytz.UTC.localize(s.start_datetime).astimezone(pytz.timezone(self.location.timezone)).hour for s in slots if s.local_date == now.date()]
                self.assertNotIn(2 if now.month == 3 else 1, local_hours)

    def test_t13_slot_mutation(self):
        slot = self.env['gt.pickup.slot']._generate(self.location)[0]
        with self.assertRaises(AccessError):
            slot.copy()

    def test_t23_confirmation(self):
        order, slots = self._order_and_slots()
        booking = self.env['gt.pickup.booking']._hold(order, slots[0])
        order.action_confirm()
        booking._confirm()
        self.assertEqual(booking.state, 'booked')
        self.assertEqual(booking, booking._confirm())

    def test_t26_failed_reschedule(self):
        self.location.capacity = 1
        order, slots = self._order_and_slots()
        booking = self.env['gt.pickup.booking']._hold(order, slots[0])
        self.env['gt.pickup.booking']._hold(order.copy(), slots[1])
        with self.assertRaises(ValidationError):
            booking._reschedule(slots[1])
        self.assertEqual(booking.slot_id, slots[0])

    def _operator(self):
        from odoo.tests.common import new_test_user
        return new_test_user(self.env, login='pickup_restricted', groups='base.group_user,gt_click_collect_slots.group_operator')

    def test_t34_restricted_operator(self):
        user = self._operator()
        self.assertFalse(self.env['gt.pickup.location'].with_user(user).search([('id', '=', self.location.id)]))
        self.location.operator_ids = user
        self.assertTrue(self.env['gt.pickup.location'].with_user(user).search([('id', '=', self.location.id)]))
        with self.assertRaises(AccessError):
            self.location.with_user(user).write({'capacity': 99})

    def test_t35_warehouse_rights(self):
        user = self._operator()
        with self.assertRaises(AccessError):
            self.location.warehouse_id.with_user(user).write({'name': 'Unauthorized'})

    def test_t36_company_isolation(self):
        user = self._operator()
        self.location.operator_ids = user
        company = self.env['res.company'].create({'name': 'Isolated company'})
        with self.assertRaises(AccessError):
            self.env['gt.pickup.location'].with_user(user).with_context(allowed_company_ids=[company.id]).search([])
