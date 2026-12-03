"""Isolated reusable native sale, receipt, reservation and multi-step fixtures."""
from uuid import uuid4
from datetime import timedelta
from odoo import fields
from .common import PickupFixtures


def receive(env, warehouse, product, quantity, lot=None, package=None):
    domain = [('product_id', '=', product.id), ('location_id', '=', warehouse.lot_stock_id.id)]
    before = sum(env['stock.quant'].search(domain).mapped('quantity'))
    picking = env['stock.picking'].create({'picking_type_id': warehouse.in_type_id.id,
        'location_id': env.ref('stock.stock_location_suppliers').id, 'location_dest_id': warehouse.lot_stock_id.id})
    move = env['stock.move'].create({'product_id': product.id, 'product_uom_qty': quantity,
        'uom_id': product.uom_id.id, 'picking_id': picking.id,
        'location_id': picking.location_id.id, 'location_dest_id': picking.location_dest_id.id})
    picking.action_confirm()
    # Supplier locations bypass reservation: native confirmation can already
    # create receiving lines. Replace those lines, never receive twice.
    move.move_line_ids.unlink()
    ml = env['stock.move.line'].create({'move_id': move.id, 'picking_id': picking.id, 'product_id': product.id,
        'uom_id': product.uom_id.id, 'quantity': quantity, 'picked': True,
        'location_id': picking.location_id.id, 'location_dest_id': warehouse.lot_stock_id.id,
        'lot_id': lot.id if lot else False, 'result_package_id': package.id if package else False})
    move.picked = True
    picking.with_context(skip_backorder=True).button_validate()
    assert move.state == 'done'
    after = sum(env['stock.quant'].search(domain).mapped('quantity'))
    assert product.uom_id.compare(after - before, quantity) == 0, 'Native receipt quantity must match the fixture exactly'
    return ml


def preparation_fixture(env, steps='ship_only', stock=5, quantity=5, tracking=False, website=None):
    f = PickupFixtures(env)
    warehouse = f.warehouse(code=uuid4().hex[:5].upper())
    if steps != 'ship_only':
        warehouse.delivery_steps = steps
    location = f.location(warehouse)
    for day in range(7):
        f.schedule(location, weekday=day)
    order = f.order(location, website=website)
    product = env['product.product'].create({'name': 'Prepared pickup product', 'type': 'consu',
        'is_storable': True, 'tracking': tracking})
    line = env['sale.order.line'].create({'order_id': order.id, 'product_id': product.id,
        'product_uom_qty': quantity, 'price_unit': 20})
    if stock and not tracking:
        receive(env, warehouse, product, stock)
    slots = env['gt.pickup.slot']._generate(location).filtered(lambda s: s.start_datetime > fields.Datetime.now()+timedelta(hours=3))
    booking = order._gt_select(slots[0].id) if website else env['gt.pickup.booking']._hold(order, slots[0])
    order.action_confirm()
    return booking, line, slots
