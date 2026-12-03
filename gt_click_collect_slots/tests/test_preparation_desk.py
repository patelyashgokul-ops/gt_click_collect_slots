"""Final desk metadata, sorting and cache integration with native inventory."""
from odoo.exceptions import ValidationError
from odoo.tests import tagged
from .common import PickupCase
from .preparation_common import preparation_fixture


@tagged('post_install', '-at_install')
class TestPreparationDesk(PickupCase):
    def test_exception_labels_and_live_cache(self):
        b, line, slots = preparation_fixture(self.env)
        self.assertEqual(b.stock_ready_line_count, 1)
        line.move_ids._do_unreserve()
        # The same environment must not retain the old readiness count.
        self.assertEqual(b.stock_ready_line_count, 0)
        self.assertFalse(b.action_recheck_stock())
        self.assertEqual(b.exception_type, 'Stock shortage')
        self.assertEqual(b.exception_severity, 'warning')
        self.assertEqual(b.exception_status, 'open')
        self.assertTrue(b.action_reserve_stock())
        self.assertEqual(b.exception_status, 'clear')

    def test_manager_review_cannot_dismiss_shortage(self):
        b, line, slots = preparation_fixture(self.env, stock=1, quantity=3)
        b.action_recheck_stock()
        wizard = self.env['gt.pickup.operation'].create({'booking_id': b.id, 'operation': 'review',
            'priority': '2', 'reason': 'Urgent replenishment review'})
        wizard.action_apply()
        self.assertEqual(b.priority, '2')
        self.assertEqual(b.exception_status, 'open')
        self.assertEqual(b._stock_evidence()[0][0]['missing'], 2)

    def test_server_time_queue_order(self):
        b, line, slots = preparation_fixture(self.env)
        other = self.factory.order(b.location_id)
        second = self.env['gt.pickup.booking']._hold(other, slots[2])
        other.action_confirm()
        # Use actual service rescheduling, rather than fabricate slot instants.
        queue = self.env['gt.pickup.booking'].with_context(pickup_preparation_queue=True).search(
            [('id', 'in', (b | second).ids)], order='queue_time,priority desc,name')
        self.assertEqual(queue, b | second)

    def test_booked_direct_cancel_rejected(self):
        b, line, slots = preparation_fixture(self.env)
        with self.assertRaises(ValidationError) as error:
            b.sale_order_id.write({'state': 'cancel'})
        self.assertIn('native sale order cancellation', str(error.exception))

    def test_completed_upstream_requires_final_operation(self):
        b, line, slots = preparation_fixture(self.env, steps='pick_ship')
        upstream = b._stock_evidence()[1]
        upstream.move_ids.picked = True
        upstream.button_validate()
        final = b._stock_evidence()[2]
        self.assertTrue(final)
        final.action_cancel()
        self.assertFalse(b.action_recheck_stock())
        self.assertIn('Missing native stock operations', b.preparation_issue)
