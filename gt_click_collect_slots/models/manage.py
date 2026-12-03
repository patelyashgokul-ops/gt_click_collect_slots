from odoo import fields, models
from odoo.exceptions import AccessError, ValidationError


class PickupManage(models.TransientModel):
    _name = 'gt.pickup.manage'
    _description = 'Manage pickup reservation'

    booking_id = fields.Many2one('gt.pickup.booking', required=True, ondelete='cascade')
    location_id = fields.Many2one(related='booking_id.location_id')
    operation = fields.Selection([
        ('reschedule', 'Reschedule'), ('cancel', 'Cancel reservation'),
        ('resolve', 'Resolve exception'),
        ('assign', 'Assign slot and resolve scheduling exception'),
    ], required=True, default='reschedule')
    destination_id = fields.Many2one('gt.pickup.slot', string='New pickup slot')
    reason = fields.Char(required=True)

    def action_apply(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group('gt_click_collect_slots.group_manager'):
            raise AccessError('Pickup manager access required.')
        booking = self.booking_id
        booking.check_access('read')
        booking._authorize(booking.location_id)
        if self.operation == 'reschedule':
            if not self.destination_id or not self.reason.strip():
                raise ValidationError('Choose a destination slot and give a reason.')
            booking._reschedule(self.destination_id, reason=self.reason)
        elif self.operation == 'cancel':
            booking._cancel(self.reason)
        elif self.operation == 'resolve':
            booking._resolve_exception(self.reason)
        elif self.operation == 'assign':
            if not self.destination_id or not self.reason.strip():
                raise ValidationError('Choose an available destination and give a resolution reason.')
            booking._manager_assign(self.destination_id, self.reason)
        else:
            raise ValidationError('Unsupported reservation operation.')
        return {'type': 'ir.actions.act_window_close'}


class PickupOrderAssign(models.TransientModel):
    _name = 'gt.pickup.order.assign'
    _description = 'Resolve order pickup scheduling'

    sale_order_id = fields.Many2one('sale.order', required=True)
    location_id = fields.Many2one('gt.pickup.location', compute='_compute_location')
    destination_id = fields.Many2one('gt.pickup.slot', required=True)
    reason = fields.Char(required=True)

    def _compute_location(self):
        for wizard in self:
            wizard.location_id = wizard.sale_order_id._gt_location() if wizard.sale_order_id else False

    def action_apply(self):
        self.ensure_one()
        self.check_access('write')
        self.sale_order_id._gt_manager_assign(self.destination_id, self.reason)
        return {'type': 'ir.actions.act_window_close'}
