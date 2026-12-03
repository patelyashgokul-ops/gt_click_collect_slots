from datetime import timedelta
from odoo import fields
from odoo.exceptions import AccessError, ValidationError, UserError
from odoo.tests import tagged
from .common import PickupCase, at_time
from .preparation_common import preparation_fixture, receive


@tagged('post_install', '-at_install')
class TestPreparation(PickupCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.employee = cls.factory.user(login='prep_employee', sales=True)
        cls.employee.group_ids += cls.env.ref('stock.group_stock_user')
        cls.manager = cls.factory.user(login='prep_manager', manager=True, sales=True)
        cls.manager.group_ids += cls.env.ref('stock.group_stock_user')

    def setUp(self):
        super().setUp()
        self.booking, self.line, self.slots = preparation_fixture(self.env)
        self.order = self.booking.sale_order_id
        self.store = self.booking.location_id
        self.store.write({'operator_ids': [(6, 0, self.employee.ids)], 'manager_id': self.manager.id})

    def start(self, booking=None):
        b = booking or self.booking
        if self.employee not in b.location_id.operator_ids:
            b.location_id.operator_ids += self.employee
        b.with_user(self.employee).action_claim()
        self.assertTrue(b.with_user(self.employee).action_start_preparation())
        return b.with_user(self.employee)

    def ready(self):
        b = self.start()
        self.assertTrue(b.action_complete_checks())
        self.assertTrue(b.action_mark_ready())
        return b

    def test_t96_t97_queue_scope(self):
        other, _line, _slots = preparation_fixture(self.env)
        queue = self.env['gt.pickup.booking'].with_user(self.employee).search([('state', '=', 'booked')])
        self.assertIn(self.booking, queue)
        self.assertNotIn(other, queue)

    def test_t98_authorized_assignment(self):
        b = self.booking.with_user(self.manager)
        b._op_authorize(manager=True)
        b._op_lock()
        b._assign_user(self.employee, 'Store shift')
        self.assertEqual(b.assigned_user_id, self.employee)
        self.assertEqual(b.assigned_by_id, self.manager)

    def test_t99_unauthorized_assignment(self):
        other, _line, _slots = preparation_fixture(self.env)
        with self.assertRaises(AccessError): other.with_user(self.employee).action_claim()
        with self.assertRaises(AccessError): self.booking.with_user(self.employee).action_assign_employee()

    def test_t100_inactive_employee(self):
        self.employee.active = False
        with self.assertRaises(ValidationError): self.booking._assign_user(self.employee)

    def test_t102_t103_preparation_start(self):
        b = self.start()
        b.action_start_preparation()
        self.assertEqual(b.state, 'preparing')
        self.assertEqual(len(b.event_ids.filtered(lambda e: e.event_type == 'preparation_started')), 1)
        self.assertEqual(len(self.order.picking_ids), 1)

    def test_t104_unconfirmed_rejected(self):
        self.booking._op_write({'state': 'held'})
        with self.assertRaises(ValidationError): self.booking.action_start_preparation()

    def test_t105_scheduling_exception(self):
        self.booking._assign_user(self.employee)
        self.booking._flag_exception('Review schedule')
        with self.assertRaises(ValidationError): self.booking.with_user(self.employee).action_start_preparation()

    def test_t106_t107_mapping(self):
        other, _line, _slots = preparation_fixture(self.env)
        rows, upstream, final, errors = self.booking._stock_evidence()
        self.assertFalse(errors)
        self.assertFalse(upstream)
        self.assertEqual(final, self.order.picking_ids)
        self.assertFalse(final & other.sale_order_id.picking_ids)
        self.assertEqual(rows[0]['ready'], 5)

    def test_t108_t166_split_moves_no_double_count(self):
        move = self.line.move_ids
        move._do_unreserve()
        move.product_uom_qty = 2
        split_picking = move.picking_id.copy({'move_ids': [(5, 0, 0)], 'backorder_id': move.picking_id.id})
        split = move.copy({'product_uom_qty': 3, 'picking_id': split_picking.id})
        split._action_confirm(merge=False)
        (move | split)._action_assign()
        rows, _up, final, errors = self.booking._stock_evidence()
        self.assertFalse(errors)
        self.assertEqual(rows[0]['ready'], 5)
        self.assertEqual(rows[0]['represented'], 5)
        self.assertEqual(len(final), 2)

    def test_t109_one_step(self):
        self.assertEqual(self.ready().state, 'ready')
        self.assertNotEqual(self.order.picking_ids.state, 'done')

    def test_t110_t118_multi_step(self):
        for steps in ('pick_ship', 'pick_pack_ship'):
            b, line, _slots = preparation_fixture(self.env, steps=steps)
            b = self.start(b)
            self.assertFalse(b.action_complete_checks())
            for _step in range(3):
                rows, upstream, final, errors = b._stock_evidence()
                available = upstream.filtered(lambda p: p.state == 'assigned')
                if not available:
                    break
                for picking in available:
                    picking.move_ids.picked = True
                    picking.button_validate()
            b.action_reserve_stock()
            self.assertTrue(b.action_complete_checks())
            self.assertTrue(b.action_mark_ready())
            self.assertTrue(all(p.state == 'done' for p in upstream))
            self.assertTrue(all(p.state != 'done' for p in final))
            self.assertEqual(b._stock_evidence()[0][0]['ready'], 5)

    def test_t111_t112_t127_shortage(self):
        b, line, _slots = preparation_fixture(self.env, stock=1, quantity=3)
        b = self.start(b)
        row = b._stock_evidence()[0][0]
        self.assertEqual((row['required'], row['ready'], row['missing']), (3, 1, 2))
        self.assertFalse(b.action_mark_ready())
        self.assertEqual(b.state, 'preparing')

    def test_t113_uom_conversion(self):
        unit = self.line.product_id.uom_id
        dozen = self.env['uom.uom'].create({'name': 'Pickup pack of five', 'relative_uom_id': unit.id, 'relative_factor': 5})
        self.line.write({'product_uom_id': dozen.id, 'product_uom_qty': 1})
        self.line.move_ids._action_assign()
        row = self.booking._stock_evidence()[0][0]
        self.assertEqual(row['required'], 5)

    def test_t114_nonphysical_lines(self):
        service = self.env['product.product'].create({'name': 'Gift wrapping', 'type': 'service'})
        self.env['sale.order.line'].create({'order_id': self.order.id, 'product_id': service.id, 'product_uom_qty': 1})
        self.assertEqual(len(self.booking._stock_evidence()[0]), 1)

    def test_t115_missing_stock(self):
        self.line.move_ids._action_cancel()
        self.booking._assign_user(self.employee)
        self.assertFalse(self.booking.action_start_preparation())
        self.assertIn('Missing native stock', self.booking.preparation_issue)
        self.assertEqual(self.booking.state, 'booked')

    def test_t116_native_reservation(self):
        self.line.move_ids._do_unreserve()
        b = self.start()
        self.assertTrue(b.action_reserve_stock())
        self.assertEqual(b._stock_evidence()[0][0]['ready'], 5)

    def test_t117_native_permissions(self):
        self.line.move_ids._do_unreserve()
        b = self.booking.with_user(self.employee)
        b.action_claim()
        # Native sale roles can themselves grant stock permissions in Odoo 20.
        # Remove both native grant sources, retaining the pickup operator role.
        self.employee.group_ids = self.env.ref('gt_click_collect_slots.group_operator') | self.env.ref('base.group_user')
        with self.assertRaises(AccessError): b.action_reserve_stock()

    def test_t119_t120_missing_tracking(self):
        for tracking in ('lot', 'serial'):
            b, line, _slots = preparation_fixture(self.env, tracking=tracking, stock=0, quantity=1)
            # Real tracked receipt and reservation, then remove tracking through native ORM.
            lot = self.env['stock.lot'].create({'name': 'Pickup trace '+tracking, 'product_id': line.product_id.id,
                'company_id': b.company_id.id})
            receive(self.env, b.warehouse_id, line.product_id, 1, lot=lot)
            line.move_ids._action_assign()
            line.move_ids.move_line_ids.lot_id = False
            b = self.start(b)
            self.assertFalse(b.action_mark_ready())
            self.assertIn('lot/serial', b.preparation_issue)

    def test_t121_duplicate_serial(self):
        b, line, _slots = preparation_fixture(self.env, tracking='serial', stock=0, quantity=2)
        lots = self.env['stock.lot'].create([{'name': f'Pickup serial {n}', 'product_id': line.product_id.id,
            'company_id': b.company_id.id} for n in range(2)])
        for lot in lots: receive(self.env, b.warehouse_id, line.product_id, 1, lot=lot)
        line.move_ids._action_assign()
        mls = line.move_ids.move_line_ids
        with self.env.cr.savepoint():
            try:
                mls[1].lot_id = mls[0].lot_id
            except (ValidationError, UserError):
                return  # Native serial constraint rejected it.
            self.assertTrue(any('serial' in e for e in b._stock_evidence()[3]))

    def test_t122_package_quantities(self):
        b, line, _slots = preparation_fixture(self.env, stock=0)
        package = self.env['stock.package'].create({'name': 'Pickup package'})
        receive(self.env, b.warehouse_id, line.product_id, 5, package=package)
        line.move_ids._action_assign()
        self.assertEqual(line.move_ids.move_line_ids.package_id, package)
        self.assertEqual(b._stock_evidence()[0][0]['ready'], 5)

    def test_t123_t124_t125_shortage_resolution(self):
        b, line, _slots = preparation_fixture(self.env, stock=1, quantity=3)
        b.location_id.manager_id = self.manager
        b = self.start(b)
        count = len(b.event_ids)
        b.action_recheck_stock()
        b.action_recheck_stock()
        self.assertEqual(len(b.event_ids), count)
        summary = 'Review pickup preparation: '+b.name
        self.assertEqual(len(b.sale_order_id.sudo().activity_ids.filtered(lambda a: a.summary == summary)), 1)
        receive(self.env, b.warehouse_id, line.product_id, 2)
        self.assertTrue(b.action_reserve_stock())
        self.assertFalse(b.preparation_issue)
        b.action_complete_checks()
        self.assertTrue(b.action_mark_ready())

    def test_t126_t129_ready_idempotency(self):
        b = self.ready()
        self.order._gt_commit()
        self.order._gt_commit()
        self.assertEqual(b.state, 'ready')
        self.assertFalse(self.order.gt_pickup_exception)
        b.action_mark_ready()
        self.assertEqual(len(b.event_ids.filtered(lambda e: e.event_type == 'ready')), 1)
        self.assertEqual(self.line.move_ids.move_line_ids.quantity, 5)

    def test_t128_requires_physical_checks(self):
        b = self.start()
        with self.assertRaises(ValidationError): b.action_mark_ready()

    def test_t130_unreserve_invalidates(self):
        b = self.ready()
        historical_ready = b.ready_datetime
        quant = self.env['stock.quant'].search([('product_id', '=', self.line.product_id.id),
            ('location_id', '=', b.warehouse_id.lot_stock_id.id)])
        with self.assertRaises(AccessError): quant.write({'quantity': 0})
        self.line.move_ids._do_unreserve()
        self.assertEqual(b.state, 'preparing')
        self.assertEqual(b.ready_datetime, historical_ready)
        self.assertFalse(b.action_mark_ready())
        self.assertTrue(b.action_reserve_stock())
        b.action_complete_checks()
        self.assertTrue(b.action_mark_ready())

    def test_t131_cancel_picking_invalidates(self):
        b = self.ready()
        self.order.picking_ids.action_cancel()
        self.assertEqual(b.state, 'preparing')
        self.assertFalse(b.action_mark_ready())

    def test_t132_product_changes_invalidate(self):
        b = self.ready()
        self.line.product_uom_qty = 6
        self.assertEqual(b.state, 'preparing')
        self.assertFalse(b._checks_valid())

    def test_t133_native_cancel(self):
        b = self.ready()
        self.order._action_cancel()
        self.assertEqual(b.state, 'cancelled')
        self.assertEqual(self.order.state, 'cancel')

    def test_t134_warehouse_change(self):
        self.start()
        warehouse = self.factory.warehouse(code='PRX')
        with self.assertRaises(ValidationError), self.cr.savepoint(): self.order.warehouse_id = warehouse

    def test_t135_t136_handover_blocked(self):
        b = self.ready()
        picking = self.order.picking_ids
        with self.assertRaises(ValidationError), self.cr.savepoint(): picking.button_validate()
        with self.assertRaises(ValidationError), self.cr.savepoint(): self.line.move_ids._action_done()
        with self.assertRaises(ValidationError), self.cr.savepoint(): self.line.move_ids.move_line_ids._action_done()
        self.assertEqual(b.state, 'ready')

    def test_t137_wizard_blocked(self):
        self.ready()
        wizard = self.env['stock.backorder.confirmation'].with_context(
            button_validate_picking_ids=self.order.picking_ids.ids).create({'pick_ids': [(6, 0, self.order.picking_ids.ids)]})
        with self.assertRaises(ValidationError), self.cr.savepoint(): wizard.process()

    def test_t138_batch_blocked(self):
        self.ready()
        other, _line, _slots = preparation_fixture(self.env)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            (self.order.picking_ids | other.sale_order_id.picking_ids).button_validate()

    def test_t139_no_partial_collection(self):
        self.ready()
        self.line.move_ids.quantity = 2
        self.assertEqual(self.booking.state, 'preparing')
        with self.assertRaises(ValidationError), self.cr.savepoint(): self.order.picking_ids.button_validate()

    def test_t140_internal_partial(self):
        b, line, _slots = preparation_fixture(self.env, steps='pick_ship', stock=2)
        b = self.start(b)
        _rows, upstream, _final, _errors = b._stock_evidence()
        picking = upstream
        picking.move_ids.picked = True
        result = picking.button_validate()
        if isinstance(result, dict):
            wizard = self.env['stock.backorder.confirmation'].with_context(result.get('context', {})).create({})
            wizard.process()
        self.assertEqual(picking.state, 'done')
        self.assertFalse(b.action_mark_ready())

    def test_t141_home_delivery_unaffected(self):
        order = self.env['sale.order'].create({'partner_id': self.order.partner_id.id,
            'warehouse_id': self.store.warehouse_id.id})
        line = self.env['sale.order.line'].create({'order_id': order.id, 'product_id': self.line.product_id.id, 'product_uom_qty': 1})
        receive(self.env, self.store.warehouse_id, line.product_id, 1)
        order.action_confirm()
        line.move_ids.picked = True
        order.picking_ids.button_validate()
        self.assertEqual(order.picking_ids.state, 'done')

    def test_t142_t165_unmanaged_pickup(self):
        order = self.factory.order(self.store)
        line = self.env['sale.order.line'].create({'order_id': order.id, 'product_id': self.line.product_id.id, 'product_uom_qty': 1})
        receive(self.env, self.store.warehouse_id, line.product_id, 1)
        order.action_confirm()
        self.assertFalse(order.gt_pickup_managed)
        line.move_ids.picked = True
        order.picking_ids.button_validate()
        self.assertEqual(order.picking_ids.state, 'done')

    def test_t143_return_unaffected(self):
        self.ready()
        final = self.line.move_ids
        returned = self.env['stock.move'].create({'product_id': self.line.product_id.id,
            'product_uom_qty': 1, 'uom_id': self.line.product_uom_id.id, 'sale_line_id': self.line.id,
            'origin_returned_move_id': final.id, 'location_id': final.location_dest_id.id,
            'location_dest_id': self.store.warehouse_id.lot_stock_id.id})
        returned._action_confirm()
        returned.quantity = 1
        returned.picked = True
        returned._action_done()
        self.assertEqual(returned.state, 'done')

    def test_t144_t145_t146_t147_t148_no_show_rules(self):
        b = self.ready()
        with at_time(b.end_datetime+timedelta(minutes=self.store.grace_minutes-1)):
            with self.assertRaises(ValidationError): b.with_user(self.manager)._mark_no_show('Customer absent')
        with at_time(b.end_datetime+timedelta(minutes=self.store.grace_minutes+1)):
            b.invalidate_recordset()
            self.assertTrue(b.pickup_overdue)
            self.assertTrue(b.no_show_review)
            b.with_user(self.manager)._mark_no_show('Customer absent after grace')
            self.assertEqual(b.state, 'no_show')

    def test_t147_retailer_delay(self):
        self.line.move_ids._do_unreserve()
        b = self.start()
        with at_time(b.end_datetime+timedelta(hours=2)):
            b.invalidate_recordset()
            self.assertTrue(b.preparation_overdue)
            self.assertFalse(b.no_show_review)
            with self.assertRaises(ValidationError): b.with_user(self.manager)._mark_no_show('Review delayed preparation')
            self.assertEqual(b.state, 'preparing')

    def make_no_show(self):
        b = self.ready()
        with at_time(b.end_datetime+timedelta(minutes=self.store.grace_minutes+1)):
            b.with_user(self.manager)._mark_no_show('Customer absent')
        return b

    def test_t149_t150_no_show_preserves_native(self):
        before = (self.order.state, self.order.picking_ids.state, self.line.move_ids.quantity)
        b = self.make_no_show()
        self.assertEqual(before, (self.order.state, self.order.picking_ids.state, self.line.move_ids.quantity))
        self.assertFalse(self.order.invoice_ids)
        self.assertEqual(b.slot_id.committed_count, 1)

    def test_t151_recover_no_show(self):
        b = self.make_no_show()
        old_slot = b.slot_id
        new = b.with_user(self.manager)._recover_no_show(self.slots[4], 'Manager agreed new time')
        self.assertEqual(new.state, 'booked')
        self.assertEqual(b.state, 'no_show')
        self.assertEqual(old_slot.committed_count, 1)
        self.assertFalse(new.preparation_completed_at)

    def test_t152_recovery_failure_atomic(self):
        b = self.make_no_show()
        old_slot = b.slot_id
        with self.assertRaises(ValidationError), self.cr.savepoint():
            b.with_user(self.manager)._recover_no_show(b.slot_id, 'Same slot invalid')
        self.assertEqual(b.state, 'no_show')
        self.assertEqual(b.slot_id, old_slot)

    def test_t153_t154_exception_resolution(self):
        self.line.move_ids._do_unreserve()
        b = self.start()
        self.assertFalse(b.action_recheck_stock())
        self.assertTrue(b.preparation_issue)
        self.assertTrue(b.action_reserve_stock())
        self.assertFalse(b.preparation_issue)
        with self.assertRaises(AccessError): b.write({'preparation_issue': False})

    def test_t155_t156_t157_isolation(self):
        other, _line, _slots = preparation_fixture(self.env)
        with self.assertRaises(AccessError): other.with_user(self.manager).action_recheck_stock()
        with self.assertRaises(AccessError): other.with_user(self.employee).action_recheck_stock()
        company = self.factory.company()
        with self.assertRaises(AccessError):
            self.booking.with_user(self.employee).with_context(allowed_company_ids=[company.id]).action_recheck_stock()
        with self.assertRaises(AccessError):
            self.booking.with_user(self.manager).with_context(allowed_company_ids=[company.id]).action_recheck_stock()

    def test_t158_audit_immutable(self):
        b = self.ready()
        with self.assertRaises(AccessError): b.event_ids.with_user(self.employee).write({'details': 'overwrite'})
        with self.assertRaises(AccessError): b.event_ids.with_user(self.manager).unlink()

    def test_t159_cron_idempotency(self):
        b = self.start()
        with at_time(b.end_datetime+timedelta(hours=2)):
            self.env['gt.pickup.booking']._cron_operations(500)
            before = len(b.event_ids)
            self.env['gt.pickup.booking']._cron_operations(500)
            self.assertEqual(len(b.event_ids), before)
            self.assertEqual(b.state, 'preparing')

    def test_t164_unsupported_route(self):
        self.line.move_ids.location_id = self.env.ref('stock.stock_location_suppliers')
        self.booking._assign_user(self.employee)
        self.assertFalse(self.booking.action_start_preparation())
        self.assertIn('Unsupported inventory route', self.booking.preparation_issue)

    def test_t167_direct_orm_transitions(self):
        self.ready()
        with self.assertRaises(AccessError): self.booking.with_user(self.manager).write({'state': 'collected'})
        with self.assertRaises(ValidationError), self.cr.savepoint(): self.line.move_ids.write({'state': 'done'})
        with self.assertRaises(ValidationError), self.cr.savepoint(): self.order.picking_ids.write({'state': 'done'})
        with self.assertRaises(ValidationError), self.cr.savepoint(): self.order.picking_ids.write({'state': 'cancel'})
        with self.assertRaises(ValidationError), self.cr.savepoint(): self.line.move_ids.write({'sale_line_id': False})
