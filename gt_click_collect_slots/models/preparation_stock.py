"""Narrow native inventory hooks; no RPC/context capability can authorize collection."""
from odoo import api, models
from odoo.exceptions import AccessError, ValidationError
from .collection import authorized


class Order(models.Model):
    _inherit = 'sale.order'

    def _gt_managed_lifecycle(self):
        self.ensure_one()
        # Explicit opt-in history only: never retrospectively enroll native pickup orders.
        return self.gt_pickup_managed or bool(self._gt_bookings().filtered(
            lambda b: b.state not in ('cancelled', 'expired') or b.exception))

    def _gt_before_stock_change(self, reason):
        for order in self.sorted('id'):
            if authorized(order, 'orders') or not order._gt_managed_lifecycle():
                continue
            bookings = order._gt_bookings().filtered(lambda b: b.state in ('booked', 'preparing', 'ready'))
            # Native checkout temporarily recomputes shipping identity while
            # switching carrier. Phase 2 owns draft/held locks; never flush that
            # intermediate identity from a preparation hook.
            if not bookings:
                continue
            service = self.env['gt.pickup.booking'].sudo().with_company(order.company_id)
            service._order_lock(order.sudo())
            bookings.invalidate_recordset()
            bookings.checklist_ids.invalidate_recordset()
            for booking in bookings.filtered(lambda b: b.state in ('preparing', 'ready')).sorted('id'):
                booking._op_lock()
                booking._invalidate_preparation(reason)

    def _gt_handover_guard(self):
        for order in self:
            if order._gt_managed_lifecycle():
                self.env['gt.pickup.booking'].sudo()._order_lock(order.sudo())
                if not authorized(order, 'orders'):
                    raise ValidationError('Use secure collection with the customer collection code.')


    def _action_cancel(self):
        for order in self.sorted('id'):
            for booking in order._gt_bookings().filtered(lambda b: b.state in ('preparing', 'ready')):
                booking._cancel('Native sale order cancellation')
        return super()._action_cancel()

    def write(self, vals):
        if {'state', 'warehouse_id', 'company_id', 'carrier_id', 'partner_shipping_id'}.intersection(vals):
            if vals.get('state') == 'cancel' and any(o._gt_bookings().filtered(lambda b: b.state in ('held', 'booked', 'preparing', 'ready')) for o in self):
                # Native _action_cancel already transitions bookings. Direct write must not strand them.
                raise ValidationError('Use native sale order cancellation for managed pickup orders.')
            self._gt_before_stock_change('Native sale order identity or state changed; recheck preparation.')
        return super().write(vals)


class SaleLine(models.Model):
    _inherit = 'sale.order.line'

    @api.model_create_multi
    def create(self, vals_list):
        orders = self.env['sale.order'].browse(sorted({v['order_id'] for v in vals_list if v.get('order_id')}))
        orders._gt_before_stock_change('Sale products changed; repeat physical preparation checks.')
        return super().create(vals_list)

    def write(self, vals):
        if {'product_id', 'product_uom_qty', 'product_uom_id', 'route_ids', 'order_id', 'is_delivery'}.intersection(vals):
            if 'order_id' in vals and any(o._gt_managed_lifecycle() for o in self.order_id):
                raise ValidationError('Managed pickup sale lines cannot be transferred to another order.')
            self.order_id._gt_before_stock_change('Sale products or quantities changed; repeat preparation checks.')
        return super().write(vals)

    def unlink(self):
        if self.env['gt.pickup.check'].sudo().search_count([('sale_line_id', 'in', self.ids)]):
            raise ValidationError('This sale line has preparation history. Set its quantity to zero and request a preparation review.')
        self.order_id._gt_before_stock_change('Sale products removed; repeat preparation checks.')
        return super().unlink()


class Move(models.Model):
    _inherit = 'stock.move'

    def _gt_orders(self):
        # Ancestors can lack sale_line_id. Native rollup includes descendants.
        moves = self.sudo()
        linked = moves | self.browse(moves._rollup_move_dests())
        return (linked.sale_line_id.order_id | moves.picking_id.sale_id | moves.reference_ids.sale_ids).sudo()

    def _gt_orders_at_source(self):
        if not self:
            return self.env['sale.order']
        reservations = self.env['stock.move.line'].sudo().search([
            ('product_id', 'in', self.product_id.ids), ('location_id', 'in', self.location_id.ids),
            ('state', 'in', ['assigned', 'partially_available']),
            ('move_id.sale_line_id.order_id.gt_pickup_managed', '=', True)])
        return reservations.move_id.sale_line_id.order_id

    def _gt_guard_final(self):
        final = self.sudo().filtered(lambda m: m.location_dest_id.usage == 'customer'
            and m.location_id.usage != 'customer')
        final._gt_orders()._gt_handover_guard()
        if final and any(o._gt_managed_lifecycle() for o in final._gt_orders()) and not authorized(final, 'moves'):
            raise ValidationError('The exact final stock operations require secure collection authorization.')

    @api.model_create_multi
    def create(self, vals_list):
        # Creation and linking share the sale-order mutex before native reservations.
        lines = self.env['sale.order.line'].sudo().browse([v['sale_line_id'] for v in vals_list if v.get('sale_line_id')])
        pickings = self.env['stock.picking'].sudo().browse([v['picking_id'] for v in vals_list if v.get('picking_id')])
        (lines.order_id | pickings.sale_id)._gt_before_stock_change('Native stock operations changed; recheck preparation.')
        result = super().create(vals_list)
        # Rollback any attempt to import completed final moves, including side effects.
        result.filtered(lambda m: m.state == 'done')._gt_guard_final()
        return result

    def write(self, vals):
        if vals.get('state') == 'done':
            self.filtered(lambda m: m.state != 'done')._gt_guard_final()
        protected = {'sale_line_id', 'picking_id', 'reference_ids'}
        if protected.intersection(vals) and any(o._gt_managed_lifecycle() for o in self._gt_orders()):
            # Moving between pickings is native backorder behavior; keep the sale link immutable.
            if 'sale_line_id' in vals and any(m.sale_line_id.id != vals['sale_line_id'] for m in self):
                raise ValidationError('Managed pickup stock sale-line links cannot be detached or replaced.')
        sensitive = {'state', 'product_id', 'product_uom_qty', 'uom_id', 'location_id', 'location_dest_id',
            'move_orig_ids', 'move_dest_ids', 'sale_line_id', 'picking_id', 'quantity', 'move_line_ids'}
        if sensitive.intersection(vals):
            self._gt_orders()._gt_before_stock_change('Native stock preparation changed; repeat stock and physical checks.')
        result = super().write(vals)
        if vals.get('location_dest_id') or vals.get('location_id') or vals.get('sale_line_id'):
            self.filtered(lambda m: m.state == 'done')._gt_guard_final()
        return result

    def unlink(self):
        self._gt_orders()._gt_before_stock_change('Native stock operation removed; recheck preparation.')
        return super().unlink()

    def _action_done(self, cancel_backorder=False):
        self.filtered(lambda m: m.state not in ('done', 'cancel'))._gt_guard_final()
        (self._gt_orders() | self._gt_orders_at_source())._gt_before_stock_change('Stock movement affects reserved pickup products; recheck preparation.')
        return super()._action_done(cancel_backorder=cancel_backorder)


class MoveLine(models.Model):
    _inherit = 'stock.move.line'

    def _gt_guard_final(self):
        final = self.sudo().filtered(lambda ml: ml.location_dest_id.usage == 'customer'
            and ml.location_id.usage != 'customer')
        orders = final.move_id._gt_orders() | final.picking_id.sale_id | final.picking_id.reference_ids.sale_ids
        orders._gt_handover_guard()
        if final and any(o._gt_managed_lifecycle() for o in orders) and not authorized(final.move_id, 'moves'):
            raise ValidationError('The exact final move lines require secure collection authorization.')

    @api.model_create_multi
    def create(self, vals_list):
        moves = self.env['stock.move'].sudo().browse([v['move_id'] for v in vals_list if v.get('move_id')])
        moves._gt_orders()._gt_before_stock_change('Reservation or tracking changed; recheck preparation.')
        result = super().create(vals_list)
        result.filtered(lambda ml: ml.state == 'done')._gt_guard_final()
        return result

    def write(self, vals):
        # Direct move-line manipulation is native supported UI, so invalidate before mutation.
        sensitive = {'quantity', 'uom_id', 'lot_id', 'lot_name', 'package_id', 'result_package_id',
            'location_id', 'location_dest_id', 'move_id', 'product_id', 'owner_id', 'picked'}
        if sensitive.intersection(vals):
            self.move_id._gt_orders()._gt_before_stock_change('Reservation, tracking or package changed; recheck preparation.')
        if vals.get('move_id') and any(o._gt_managed_lifecycle() for o in self.move_id._gt_orders()):
            target = self.env['stock.move'].browse(vals['move_id'])
            for move in self.move_id:
                if (not target.exists() or not move.sale_line_id or target.sale_line_id != move.sale_line_id
                        or target.company_id != move.company_id or target.product_id != move.product_id
                        or target.location_id != move.location_id or target.location_dest_id != move.location_dest_id
                        or target.picking_type_id != move.picking_type_id or target.state in ('done', 'cancel')):
                    raise ValidationError('Managed pickup reservation lines cannot be moved to unrelated operations.')
        return super().write(vals)

    def unlink(self):
        self.move_id._gt_orders()._gt_before_stock_change('Native stock unreserved; repeat preparation checks.')
        return super().unlink()

    def _action_done(self):
        self._gt_guard_final()
        # Direct move-line completion must also serialize internal preparation.
        self.move_id._gt_orders()._gt_before_stock_change('Internal preparation operation completed; recheck stock.')
        return super()._action_done()


class Picking(models.Model):
    _inherit = 'stock.picking'

    def _gt_guard_final(self):
        self.move_ids._gt_guard_final()
        final = self.sudo().filtered(lambda p: p.location_dest_id.usage == 'customer'
            and p.location_id.usage != 'customer')
        final.sale_id._gt_handover_guard()
        if final and any(o._gt_managed_lifecycle() for o in final.sale_id) and not authorized(final, 'pickings'):
            raise ValidationError('The exact final transfers require secure collection authorization.')

    def button_validate(self):
        self.filtered(lambda p: p.state != 'done')._gt_guard_final()
        return super().button_validate()

    def _action_done(self):
        self.filtered(lambda p: p.state != 'done')._gt_guard_final()
        return super()._action_done()

    def write(self, vals):
        if vals.get('state') == 'done':
            self.filtered(lambda p: p.state != 'done')._gt_guard_final()
        if vals.get('state') == 'cancel':
            for picking in self:
                if (picking.move_ids.filtered(lambda m: m.state != 'cancel')
                        and any(o._gt_managed_lifecycle() for o in picking.move_ids._gt_orders())):
                    raise ValidationError('Use native stock cancellation for managed pickup operations.')
        if {'location_id', 'location_dest_id', 'picking_type_id', 'company_id'}.intersection(vals):
            self.move_ids._gt_orders()._gt_before_stock_change('Warehouse operation identity changed; recheck stock.')
        return super().write(vals)

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        records.filtered(lambda p: p.state == 'done')._gt_guard_final()
        return records


class Quant(models.Model):
    _inherit = 'stock.quant'

    def _gt_ready_reservations(self):
        if not self:
            return self.env['stock.move.line']
        reservations = self.env['stock.move.line'].sudo().search([
            ('product_id', 'in', self.product_id.ids), ('location_id', 'in', self.location_id.ids),
            ('state', 'in', ['assigned', 'partially_available']),
            ('move_id.sale_line_id.order_id.gt_pickup_booking_ids.state', '=', 'ready')])
        return reservations.filtered(lambda ml: not authorized(ml.move_id, 'moves'))

    def write(self, vals):
        decreasing = self.filtered(lambda q: ('quantity' in vals and q.product_id.uom_id.compare(vals['quantity'], q.quantity) < 0)
            or ('reserved_quantity' in vals and q.product_id.uom_id.compare(vals['reserved_quantity'], q.reserved_quantity) < 0))
        if decreasing._gt_ready_reservations():
            # Supported stock operations invalidate before touching quants.
            # Reject uncoordinated low-level writes without acquiring order
            # locks after the native quant lock (which would invert lock order).
            raise AccessError('Use a native stock operation or inventory count to change stock reserved for a ready pickup.')
        return super().write(vals)

    def unlink(self):
        if self.filtered(lambda q: not q.product_id.uom_id.is_zero(q.quantity)
                or not q.product_id.uom_id.is_zero(q.reserved_quantity))._gt_ready_reservations():
            raise AccessError('Stock backing a ready pickup cannot be deleted directly.')
        return super().unlink()

    def _apply_inventory(self, date=None):
        reservations = self.env['stock.move.line'].sudo().search([
            ('product_id', 'in', self.product_id.ids), ('location_id', 'in', self.location_id.ids),
            ('state', 'in', ['assigned', 'partially_available']),
            ('move_id.sale_line_id.order_id.gt_pickup_managed', '=', True)])
        reservations.move_id.sale_line_id.order_id._gt_before_stock_change('Native inventory count changed; recheck preparation.')
        return super()._apply_inventory(date=date)


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    def write(self, vals):
        if {'tracking', 'store_by', 'is_storable', 'type', 'uom_id'}.intersection(vals):
            lines = self.env['sale.order.line'].sudo().search([
                ('product_id.product_tmpl_id', 'in', self.ids),
                ('order_id.gt_pickup_managed', '=', True),
                ('order_id.gt_pickup_booking_ids.state', 'in', ['preparing', 'ready'])])
            lines.order_id._gt_before_stock_change('Product tracking or unit configuration changed; recheck preparation.')
        return super().write(vals)
