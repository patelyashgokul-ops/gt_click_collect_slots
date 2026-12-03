"""Live read-only slot analysis. Slot IDs and historical capacities are preserved."""
from odoo import fields, models, tools
from odoo.exceptions import AccessError


class SlotReport(models.Model):
    _name = 'gt.pickup.slot.report'
    _description = 'Live pickup slot utilization'
    _auto = False
    _rec_name = 'slot_id'
    _order = 'start_datetime, id'
    _depends = {
        'gt.pickup.slot': ['location_id', 'company_id', 'local_date', 'start_datetime', 'end_datetime', 'capacity', 'active'],
        'gt.pickup.booking': ['slot_id', 'state', 'hold_expiry'],
    }

    slot_id = fields.Many2one('gt.pickup.slot', readonly=True)
    location_id = fields.Many2one('gt.pickup.location', readonly=True)
    company_id = fields.Many2one('res.company', readonly=True)
    local_date = fields.Date(readonly=True)
    start_datetime = fields.Datetime(readonly=True)
    end_datetime = fields.Datetime(readonly=True)
    capacity = fields.Integer(readonly=True)
    held_count = fields.Integer(readonly=True)
    committed_count = fields.Integer(readonly=True)
    available_capacity = fields.Integer(readonly=True)
    unavailable = fields.Boolean(readonly=True)
    full = fields.Boolean(readonly=True)
    integrity_issue = fields.Boolean(readonly=True)

    def init(self):
        if not self.env.su:
            raise AccessError(self.env._('Report initialization requires the system service.'))
        tools.drop_view_if_exists(self.env.cr, self._table)
        self.env.cr.execute('''CREATE VIEW gt_pickup_slot_report AS
            SELECT s.id, s.id AS slot_id, s.location_id, s.company_id, s.local_date,
                s.start_datetime, s.end_datetime,
                CASE WHEN s.active THEN s.capacity ELSE 0 END AS capacity,
                COALESCE(u.holds,0)::integer AS held_count, COALESCE(u.committed,0)::integer AS committed_count,
                CASE WHEN s.active THEN s.capacity-COALESCE(u.holds,0)-COALESCE(u.committed,0) ELSE 0 END::integer AS available_capacity,
                NOT s.active AS unavailable,
                s.active AND COALESCE(u.holds,0)+COALESCE(u.committed,0)>=s.capacity AS full,
                (s.capacity<=0 OR COALESCE(u.holds,0)+COALESCE(u.committed,0)>s.capacity
                    OR (NOT s.active AND COALESCE(u.holds,0)+COALESCE(u.committed,0)>0)) AS integrity_issue
            FROM gt_pickup_slot s LEFT JOIN LATERAL (
                SELECT count(*) FILTER (WHERE b.state='held' AND b.hold_expiry > timezone('UTC', statement_timestamp())) AS holds,
                    count(*) FILTER (WHERE b.state IN ('booked','preparing','ready','collected','no_show')) AS committed
                FROM gt_pickup_booking b WHERE b.slot_id=s.id
            ) u ON TRUE''')

    def create(self, vals_list):
        raise AccessError(self.env._('Slot reports are read only.'))

    def write(self, values):
        raise AccessError(self.env._('Slot reports are read only.'))

    def unlink(self):
        raise AccessError(self.env._('Slot reports are read only.'))


class SecurityReport(models.Model):
    _name = 'gt.pickup.security.report'
    _description = 'Sanitized current collection credential status'
    _auto = False
    _rec_name = 'booking_id'
    _depends = {
        'gt.pickup.booking': ['company_id', 'location_id', 'assigned_user_id', 'pickup_date', 'credential_version'],
        'gt.pickup.otp': ['booking_id', 'version', 'state', 'expires_at'],
    }

    booking_id = fields.Many2one('gt.pickup.booking', readonly=True)
    company_id = fields.Many2one('res.company', readonly=True)
    location_id = fields.Many2one('gt.pickup.location', readonly=True)
    assigned_user_id = fields.Many2one('res.users', readonly=True)
    pickup_date = fields.Date(readonly=True)
    state = fields.Selection([(s, s.title()) for s in ('active', 'locked', 'expired', 'invalidated', 'consumed')], readonly=True)

    def init(self):
        if not self.env.su:
            raise AccessError(self.env._('Report initialization requires the system service.'))
        tools.drop_view_if_exists(self.env.cr, self._table)
        self.env.cr.execute('''CREATE VIEW gt_pickup_security_report AS
            SELECT b.id, b.id AS booking_id, b.company_id, b.location_id, b.assigned_user_id, b.pickup_date,
                CASE WHEN c.state='active' AND c.expires_at<=timezone('UTC',statement_timestamp())
                    THEN 'expired' ELSE c.state END AS state
            FROM gt_pickup_booking b JOIN gt_pickup_otp c ON c.booking_id=b.id AND c.version=b.credential_version''')

    def create(self, values):
        raise AccessError(self.env._('Collection security reports are read only.'))

    def write(self, values):
        raise AccessError(self.env._('Collection security reports are read only.'))

    def unlink(self):
        raise AccessError(self.env._('Collection security reports are read only.'))
