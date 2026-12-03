"""Phase 2 service/commitment tests, with actual native sale confirmation."""
from datetime import timedelta
import json
from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from .common import PickupCase, at_time


@tagged('post_install', '-at_install')
class TestCheckout(PickupCase):
    def setUp(self):
        super().setUp()
        self.website = self.factory.website()
        self.website.write({'gt_slots_enabled': True, 'gt_reschedule_enabled': True})
        self.order = self.factory.order(self.location, self.website)
        self.product = self.env['product.product'].create({'name': 'Website pickup item', 'type': 'consu', 'list_price': 20})
        self.line = self.env['sale.order.line'].create({'order_id': self.order.id, 'product_id': self.product.id, 'product_uom_qty': 1})
        self.slots = self.env['gt.pickup.slot']._generate(self.location)
        self.slot = self.slots[2]

    def reserve(self):
        return self.order._gt_select(self.slot.id)

    def confirm(self):
        booking = self.reserve()
        self.order.action_confirm()
        self.assertEqual(booking.state, 'booked')
        return booking

    def test_t41_settings(self):
        self.assertTrue(self.website.gt_slots_enabled)
        self.website.gt_slots_enabled = False
        with self.assertRaises(ValidationError): self.reserve()

    def test_t42_native_location(self):
        self.order.partner_shipping_id.pickup_location_data = {'id': self.location.warehouse_id.id + 999}
        with self.assertRaises(ValidationError): self.reserve()

    def test_t43_availability(self):
        data = self.order._gt_availability()
        self.assertTrue(data)
        self.assertNotIn('remaining', data[0])
        self.assertEqual(set(data[0]), {'reference', 'date', 'start', 'end', 'timezone', 'available'})
        self.website.gt_show_capacity = True
        self.assertEqual(self.order._gt_availability()[0]['remaining'], 5)

    def test_t44_closed(self):
        self.factory.closure(self.location, self.slot.local_date)
        self.assertFalse(self.order._gt_availability())

    def test_t45_full(self):
        self.location.capacity = 1
        self.reserve()
        other = self.order.copy()
        with self.assertRaises(ValidationError): other._gt_select(self.slot.id)
        self.assertNotIn(self.slot.id, [s['reference'] for s in other._gt_availability()])

    def test_t46_preparation(self):
        self.location.preparation_minutes = 240
        with self.assertRaises(ValidationError): self.reserve()

    def test_t47_reserve(self):
        booking = self.reserve()
        self.assertEqual(booking.state, 'held')
        self.assertEqual(booking.sale_order_id, self.order)
        self.assertFalse(self.order.picking_ids)

    def test_t48_duplicate(self):
        booking = self.reserve()
        expiry = booking.hold_expiry
        self.assertEqual(self.reserve(), booking)
        self.assertEqual(booking.hold_expiry, expiry)
        self.assertEqual(len(self.order._gt_bookings()), 1)

    def test_t49_reload(self):
        booking = self.reserve()
        self.order.invalidate_recordset()
        self.assertEqual(self.reserve(), booking)

    def test_t50_replace(self):
        booking = self.reserve()
        start, expiry = booking.hold_started, booking.hold_expiry
        self.order._gt_select(self.slots[3].id)
        self.assertEqual(booking.slot_id, self.slots[3])
        self.assertEqual((booking.hold_started, booking.hold_expiry), (start, expiry))

    def test_t51_failed_replace(self):
        self.location.capacity = 1
        booking = self.reserve()
        self.order.copy()._gt_select(self.slots[3].id)
        with self.assertRaises(ValidationError): self.order._gt_select(self.slots[3].id)
        self.assertEqual(booking.slot_id, self.slot)
        self.assertTrue(booking._revalidate())

    def test_t52_expiry(self):
        booking = self.reserve()
        with at_time(booking.hold_expiry + timedelta(seconds=1)):
            with self.assertRaises(ValidationError): self.order._gt_require_hold()
            self.assertEqual(self.reserve().state, 'held')
            self.assertEqual(booking.state, 'expired')

    def test_t53_delivery(self):
        booking = self.reserve()
        carrier = self.env['delivery.carrier'].create({'name': 'Home delivery', 'product_id': self.product.id, 'delivery_type': 'fixed'})
        self.order._set_delivery_method(carrier)
        self.assertEqual(booking.state, 'cancelled')
        self.assertFalse(self.order._gt_requires_slot())
        self.order._gt_handover_guard()

    def test_native_same_pickup_refresh_preserves_hold(self):
        payload = self.location.warehouse_id._prepare_pickup_location_data()
        self.order.partner_shipping_id.pickup_location_data = payload
        booking = self.reserve()
        expiry = booking.hold_expiry
        for _ in range(2):
            self.order.set_pickup_location(json.dumps(payload))
        self.assertEqual(booking.state, 'held')
        self.assertEqual(booking.hold_expiry, expiry)
        self.assertEqual(self.order._gt_bookings().filtered(lambda b: b.state == 'held'), booking)
        self.assertTrue(booking._revalidate())

    def test_changed_pickup_payload_releases_hold(self):
        payload = self.location.warehouse_id._prepare_pickup_location_data()
        self.order.partner_shipping_id.pickup_location_data = payload
        booking = self.reserve()
        self.order.with_context(_gt_delivery_refresh=True).set_pickup_location(json.dumps(dict(payload, name='Changed pickup address')))
        self.assertEqual(booking.state, 'cancelled')
        self.assertFalse(self.order._gt_bookings().filtered(lambda b: b.state == 'held'))

    def test_expired_hold_native_refresh_does_not_extend(self):
        payload = self.location.warehouse_id._prepare_pickup_location_data()
        self.order.partner_shipping_id.pickup_location_data = payload
        booking = self.reserve()
        expiry = booking.hold_expiry
        with at_time(expiry+timedelta(seconds=1)):
            self.order.with_context(keep_pickup_location=True)._set_delivery_method(self.order.carrier_id, rate=0)
            self.order.set_pickup_location(json.dumps(payload))
            self.assertEqual(booking.hold_expiry, expiry)
            self.slot._counts()
            self.assertEqual(self.slot.held_count, 0)
            with self.assertRaises(ValidationError):
                self.order._gt_require_hold()

    def test_t54_store_change(self):
        booking = self.reserve()
        self.order.set_pickup_location('{}')
        self.assertEqual(booking.state, 'cancelled')

    def test_t55_empty_cart(self):
        booking = self.reserve()
        self.order._cart_update_order_line(self.line, 0)
        self.assertEqual(booking.state, 'cancelled')

    def test_t56_cart_revalidation(self):
        booking = self.reserve()
        self.order._cart_update_order_line(self.line, 2)
        self.assertEqual(booking.state, 'held')
        self.assertTrue(booking._revalidate())

    def test_t59_login_identity(self):
        booking = self.reserve()
        self.order.partner_id = self.env['res.partner'].create({'name': 'Authenticated native cart customer'})
        self.assertEqual(booking.state, 'cancelled')
        self.assertFalse(self.order._gt_bookings().filtered(lambda b: b.state == 'held'))

    def test_t61_forged_slot(self):
        other = self.factory.location(self.factory.warehouse(code='FORG'))
        self.factory.schedule(other)
        foreign_slot = self.env['gt.pickup.slot']._generate(other)[0]
        with self.assertRaises(ValidationError): self.order._gt_select(foreign_slot.id)
        self.assertFalse(self.order._gt_bookings())

    def test_t62_website_policy(self):
        self.location.website_ids = self.factory.website(name='Other website')
        with self.assertRaises(ValidationError): self.reserve()

    def test_t63_company(self):
        company = self.factory.company()
        self.website.company_id = company
        with self.assertRaises(ValidationError): self.reserve()

    def test_t64_confirmation_bypass(self):
        with self.assertRaises(ValidationError): self.order.action_confirm()
        with self.assertRaises(ValidationError): self.order.with_context(_gt_payment_commit=True).action_confirm()
        self.assertEqual(self.order.state, 'draft')

    def test_t66_native_confirm(self):
        booking = self.confirm()
        self.assertEqual(self.order.state, 'sale')
        self.assertTrue(booking.booked_datetime)
        self.assertEqual(len(booking.event_ids.filtered(lambda e: e.event_type == 'confirmed')), 1)

    def test_t70_retry_valid(self):
        booking = self.reserve()
        self.order._gt_require_hold()
        self.assertEqual(self.reserve(), booking)

    def test_t71_retry_expired(self):
        booking = self.reserve()
        with at_time(booking.hold_expiry):
            with self.assertRaises(ValidationError): self.order._gt_require_hold()

    def test_t75_zero_value(self):
        self.line.price_unit = 0
        booking = self.reserve()
        self.order._validate_order()
        self.assertEqual(self.order.state, 'sale')
        self.assertEqual(booking.state, 'booked')
        self.assertFalse(self.order.transaction_ids)

    def test_t77_confirmation_details(self):
        booking = self.confirm()
        html = self.env['ir.ui.view']._render_template('gt_click_collect_slots.booking_details', {'order': self.order})
        self.assertIn(booking.name, html)
        self.assertIn('Pickup Scheduled', html)

    def test_t78_exception_details(self):
        self.reserve()
        self.order._gt_exception('Internal confidential diagnostic')
        html = self.env['ir.ui.view']._render_template('gt_click_collect_slots.booking_details', {'order': self.order})
        self.assertIn('pickup time is not confirmed', html)
        self.assertNotIn('confidential diagnostic', html)
        self.assertNotIn('Your pickup has been scheduled', html)

    def test_t79_reschedule(self):
        booking = self.confirm()
        self.order._gt_select(self.slots[3].id, reschedule=True)
        self.assertEqual(booking.slot_id, self.slots[3])
        self.assertEqual(len(self.order._gt_bookings()), 1)
        self.assertTrue(booking.event_ids.filtered(lambda e: e.event_type == 'rescheduled' and e.previous_slot_id == self.slot))

    def test_t80_full_reschedule(self):
        self.location.capacity = 1
        booking = self.confirm()
        self.order.copy()._gt_select(self.slots[3].id)
        with self.assertRaises(ValidationError): self.order._gt_select(self.slots[3].id, reschedule=True)
        self.assertEqual(booking.slot_id, self.slot)

    def test_t81_cutoff(self):
        booking = self.confirm()
        with at_time(booking.start_datetime):
            with self.assertRaises(ValidationError): self.order._gt_select(self.slots[3].id, reschedule=True)

    def test_t83_preparing(self):
        booking = self.confirm()
        self.cr.execute("UPDATE gt_pickup_booking SET state='preparing' WHERE id=%s", [booking.id])
        booking.invalidate_recordset()
        with self.assertRaises(ValidationError): self.order._gt_select(self.slots[3].id, reschedule=True)

    def test_t84_t85_cancel(self):
        booking = self.confirm()
        self.order._action_cancel()
        self.order._action_cancel()
        self.assertEqual(booking.state, 'cancelled')
        self.assertEqual(len(booking.event_ids.filtered(lambda e: e.event_type == 'cancelled')), 1)

    def test_t88_fulfillment(self):
        self.reserve()
        with self.assertRaises(ValidationError): self.order._gt_handover_guard()
        self.confirm()
        with self.assertRaises(ValidationError): self.order._gt_handover_guard()
        self.order._gt_exception('Review required')
        with self.assertRaises(ValidationError): self.order._gt_handover_guard()

    def test_t89_shipping(self):
        self.order.carrier_id = False
        self.assertFalse(self.order._gt_requires_slot())
        self.order.action_confirm()
        self.order._gt_handover_guard()
        self.assertFalse(self.order._gt_bookings())

    def test_t93_unmanaged(self):
        warehouse = self.factory.warehouse(code='UNMG')
        self.order.carrier_id.warehouse_ids |= warehouse
        self.order.partner_shipping_id.pickup_location_data = {'id': warehouse.id}
        self.order.warehouse_id = warehouse
        self.assertFalse(self.order._gt_requires_slot())
        self.order.action_confirm()
        self.assertFalse(self.order._gt_bookings())

    def test_t94_disabled_guards(self):
        self.confirm()
        self.website.gt_slots_enabled = False
        self.assertTrue(self.order._gt_requires_slot())
        with self.assertRaises(ValidationError): self.order._gt_handover_guard()
        self.order._gt_exception('Review required')
        with self.assertRaises(ValidationError): self.order._gt_handover_guard()

    def test_managed_missing_configuration(self):
        self.order.warehouse_id.gt_slots_managed = True
        self.location.active = False
        self.assertTrue(self.order._gt_requires_slot())
        with self.assertRaises(ValidationError): self.order.action_confirm()

    def test_metadata_rpc_protection(self):
        with self.assertRaises(AccessError): self.order.write({'gt_pickup_exception': False})
        with self.assertRaises(AccessError): self.order.copy({'gt_pickup_managed': True})

    def test_extension_bounded(self):
        booking = self.reserve()
        started = booking.hold_started
        for minutes in range(9, 60, 9):
            with at_time(started+timedelta(minutes=minutes)):
                booking._extend_hold()
        self.assertLessEqual(booking.hold_expiry, started+timedelta(minutes=60))

    def test_native_outbound_move_guard(self):
        self.confirm()
        moves = self.order.picking_ids.move_ids.filtered(lambda m: m.location_dest_id.usage == 'customer')
        self.assertTrue(moves)
        self.order._gt_exception('Native outbound guard test')
        with self.assertRaises(ValidationError):
            moves._action_done()
        self.assertFalse(moves.filtered(lambda m: m.state == 'done'))

    def test_manager_resolves_order_without_original_hold(self):
        # Isolate a legacy/native commitment without an original hold.
        self.cr.execute("UPDATE sale_order SET state='sale' WHERE id=%s", [self.order.id])
        self.order.invalidate_recordset()
        self.order._gt_exception('Legacy committed order missing pickup reservation')
        manager = self.factory.user(login='gt_no_hold_manager', manager=True, sales=True)
        self.location.manager_id = manager
        order = self.order.with_user(manager)
        self.assertEqual(order.action_gt_assign_pickup()['res_model'], 'gt.pickup.order.assign')
        wizard = self.env['gt.pickup.order.assign'].with_user(manager).create({
            'sale_order_id': order.id, 'destination_id': self.slot.id, 'reason': 'Customer agreed to this time',
        })
        wizard.action_apply()
        self.assertFalse(self.order.gt_pickup_exception)
        self.assertEqual(self.order._gt_bookings().state, 'booked')
        with self.assertRaises(ValidationError): self.order._gt_handover_guard()
