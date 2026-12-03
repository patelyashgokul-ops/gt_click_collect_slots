"""Isolated providers, actual native transaction states and post-processing.

No network requests or real financial transactions are performed.
"""
from datetime import timedelta
from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import tagged
from .common import PickupCase, at_time


@tagged('post_install', '-at_install')
class TestCheckoutPayment(PickupCase):
    def setUp(self):
        super().setUp()
        self.website = self.factory.website()
        self.website.gt_slots_enabled = True
        self.order = self.factory.order(self.location, self.website)
        product = self.env['product.product'].create({'name': 'Payment test pickup', 'type': 'service'})
        self.env['sale.order.line'].create({'order_id': self.order.id, 'product_id': product.id, 'product_uom_qty': 1, 'price_unit': 20})
        self.slots = self.env['gt.pickup.slot']._generate(self.location)
        self.slot = self.slots[4]
        self.booking = self.order._gt_select(self.slot.id)
        self.provider = self.env['payment.provider'].create({'name': 'Isolated pickup provider', 'code': 'none', 'is_live': False, 'company_id': self.order.company_id.id})
        self.method = self.env['payment.method'].create({'name': 'Isolated pickup method', 'code': 'gt_test', 'provider_id': self.provider.id, 'active': True})

    def transaction(self, **values):
        return self.env['payment.transaction'].create(dict({
            'provider_id': self.provider.id, 'payment_method_id': self.method.id,
            'reference': self.env['ir.sequence'].next_by_code('sale.order') + '-GT-PAY',
            'amount': self.order.amount_total, 'currency_id': self.order.currency_id.id,
            'partner_id': self.order.partner_id.id, 'operation': 'online_direct',
            'sale_order_ids': [(6, 0, self.order.ids)],
        }, **values))

    def success(self, tx):
        tx.with_context(payment_safe_write=True)._set_done()
        tx._post_process_with_lock()

    def test_t66_t67_native_payment(self):
        tx = self.transaction()
        self.success(tx)
        self.assertEqual(tx.state, 'done')
        self.assertEqual(self.order.state, 'sale')
        self.assertEqual(self.booking.state, 'booked')
        count = len(self.booking.event_ids)
        tx._post_process_with_lock()
        self.assertEqual(len(self.booking.event_ids), count)
        self.assertEqual(len(self.order._gt_bookings()), 1)

    def test_t68_failed(self):
        tx = self.transaction()
        tx.with_context(payment_safe_write=True)._set_error('Isolated provider declined')
        tx._post_process_with_lock()
        self.assertEqual(self.booking.state, 'held')
        self.assertEqual(self.order.state, 'draft')
        self.order._gt_require_hold()

    def test_t69_cancelled(self):
        tx = self.transaction()
        tx.with_context(payment_safe_write=True)._set_canceled()
        tx._post_process_with_lock()
        self.assertEqual(self.booking.state, 'held')
        self.assertEqual(self.order.state, 'draft')

    def test_t72_late_available(self):
        tx = self.transaction()
        with at_time(self.booking.hold_expiry+timedelta(seconds=1)):
            self.success(tx)
            self.assertEqual(self.order.state, 'sale')
            self.assertFalse(self.order.gt_pickup_exception)
            self.assertEqual(self.booking.state, 'expired')
            booked = self.order._gt_bookings().filtered(lambda b: b.state == 'booked')
            self.assertEqual(len(booked), 1)
            self.assertEqual(booked.slot_id, self.slot)

    def late_full(self):
        # Capacity policy cannot be reduced below current usage; one live hold fits.
        self.location.capacity = 1
        tx = self.transaction()
        with at_time(self.booking.hold_expiry+timedelta(seconds=1)):
            other = self.order.copy()
            other._gt_select(self.slot.id)
            other.action_confirm()
            self.success(tx)
        self.assertEqual(tx.state, 'done')
        self.assertEqual(self.order.state, 'sale')
        self.assertTrue(self.order.gt_pickup_exception)
        self.slot._counts()
        self.assertEqual(self.slot.committed_count, 1)
        self.assertFalse(self.order._gt_bookings().filtered(lambda b: b.state == 'booked'))
        return tx

    def test_t73_late_full(self):
        self.late_full()
        with self.assertRaises(ValidationError): self.order._gt_handover_guard()

    def test_t74_duplicate_late(self):
        tx = self.late_full()
        count = len(self.booking.event_ids)
        activities = self.order.activity_ids
        tx._post_process_with_lock()
        self.order._gt_commit()
        self.assertEqual(len(self.booking.event_ids), count)
        self.assertEqual(self.order.activity_ids, activities)

    def test_t76_native_pay_on_site(self):
        provider = self.env.ref('website_sale_collect.payment_provider_on_site')
        method = provider._get_pm_from_code('pay_on_site')
        tx = self.transaction(provider_id=provider.id, payment_method_id=method.id)
        tx.with_context(payment_safe_write=True)._set_pending()
        tx._post_process_with_lock()
        self.assertEqual(tx.state, 'pending')
        self.assertEqual(self.order.state, 'sale')
        self.assertEqual(self.booking.state, 'booked')

    def test_pending_is_not_confirmation(self):
        tx = self.transaction()
        tx.with_context(payment_safe_write=True)._set_pending()
        tx._post_process_with_lock()
        self.assertEqual(self.order.state, 'sent')
        self.assertEqual(self.booking.state, 'held')

    def test_authorized_native_amount_requirement(self):
        tx = self.transaction(amount=1)
        tx.with_context(payment_safe_write=True)._set_authorized()
        tx._post_process_with_lock()
        self.assertNotEqual(self.order.state, 'sale')
        self.assertEqual(self.booking.state, 'held')

    def test_t86_manager_resolution(self):
        self.late_full()
        replacement = self.booking._manager_assign(self.slots[5], 'Customer agreed to next available time')
        self.assertEqual(replacement.state, 'booked')
        self.assertEqual(replacement.slot_id, self.slots[5])
        self.assertFalse(self.order.gt_pickup_exception)
        self.assertFalse(self.booking.exception)
        self.order._gt_handover_guard()

    def test_t87_no_manager_capacity_override(self):
        self.late_full()
        with self.assertRaises(ValidationError): self.booking._manager_assign(self.slot, 'Manager cannot overbook')
        self.assertTrue(self.order.gt_pickup_exception)

    def test_t95_stale_failure(self):
        failed = self.transaction()
        self.success(self.transaction())
        failed.with_context(payment_safe_write=True)._set_error('Old failed transaction')
        failed._post_process_with_lock()
        self.assertEqual(self.booking.state, 'booked')
        self.assertFalse(self.order.gt_pickup_exception)
        self.assertEqual(self.order.state, 'sale')
