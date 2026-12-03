"""Real native inventory and restricted-user security for collection and mail."""
from datetime import timedelta
import os
import logging
from unittest.mock import patch, MagicMock

from odoo import fields
from odoo.exceptions import AccessError, ValidationError, UserError
from odoo.tests import tagged
from .common import PickupCase, at_time
from .preparation_common import preparation_fixture


@tagged('post_install', '-at_install')
class TestCollection(PickupCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.employee = cls.factory.user(login='collect_operator', sales=True)
        cls.manager = cls.factory.user(login='collect_manager', sales=True, manager=True)
        for user in cls.employee | cls.manager:
            user.group_ids += cls.env.ref('stock.group_stock_user')
            user.group_ids += cls.env.ref('base.group_allow_export')
        cls.env.company.email = 'store@example.invalid'

    def setUp(self):
        super().setUp()
        self.b, self.line, self.slots = preparation_fixture(self.env)
        self.b.sale_order_id.partner_id.email = 'customer@example.invalid'
        self.b.location_id.write({'operator_ids': [(6, 0, self.employee.ids)], 'manager_id': self.manager.id})
        self.b = self.b.with_user(self.employee)
        self.code = '004281'

    def ready(self):
        self.b.action_claim()
        self.b.action_start_preparation()
        self.b.action_complete_checks()
        with patch('odoo.addons.gt_click_collect_slots.models.collection.secrets.randbelow', return_value=4281):
            self.assertTrue(self.b.action_mark_ready())
        return self.b._current_credential()

    def events(self, kind):
        return self.env['gt.pickup.notification'].sudo().search([('booking_id', '=', self.b.id), ('kind', '=', kind)])

    def test_t168_policy(self):
        for values in ({'otp_max_attempts': 0}, {'otp_max_hours': 169}, {'otp_cooldown_seconds': 0}, {'otp_hourly_limit': 4}, {'reminder_minutes': -1}):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.b.location_id.sudo().write(values)

    def test_t169_t170_t171_t172_t175_t176_t178_issuance(self):
        self.assertFalse(self.b._current_credential())
        c = self.ready()
        self.assertNotEqual(c.digest, self.code)
        self.assertEqual(len(c.digest), 64)
        self.assertEqual(len(c.salt), 64)
        self.assertNotIn('code', c._fields)
        self.assertEqual(c.max_attempts, 5)
        self.assertLessEqual(c.expires_at, c.issued_at+timedelta(hours=72))
        self.assertEqual(self.env['gt.pickup.otp'].sudo().search_count([('booking_id', '=', self.b.id), ('state', '=', 'active')]), 1)
        self.assertFalse(self.b._collect(self.code))

    def test_t173_t237_digest_and_mail_access(self):
        c = self.ready()
        event = self.events('ready')
        self.assertTrue(event.mail_id)
        for user in self.employee | self.manager:
            with self.assertRaises(AccessError): c.with_user(user).read(['digest'])
            with self.assertRaises(AccessError): c.with_user(user).export_data(['digest'])
            with self.assertRaises(AccessError): event.mail_id.with_user(user).read(['body_html'])
            with self.assertRaises(AccessError): event.mail_id.mail_message_id.with_user(user).read(['body'])
            with self.assertRaises(AccessError): event.mail_id.with_user(user).send()
        self.assertFalse(self.env['mail.message'].with_user(self.employee).search([('id', '=', event.mail_id.mail_message_id.id)]))

    def test_t174_missing_secret(self):
        self.b.action_claim()
        self.b.action_start_preparation()
        self.b.action_complete_checks()
        with patch.dict(os.environ, {'GT_PICKUP_OTP_SECRET': ''}):
            with self.assertRaises(ValidationError), self.env.cr.savepoint(): self.b.action_mark_ready()
        self.b.invalidate_recordset()
        self.assertEqual(self.b.state, 'preparing')
        self.assertFalse(self.b._current_credential())

    def test_t177_t232_idempotency(self):
        self.ready()
        for _ in range(3): self.b.action_mark_ready()
        self.assertEqual(self.b.credential_version, 1)
        self.assertEqual(len(self.events('ready')), 1)

    def test_t179_t199_t200_t201_t202_t203_t204_t231_success(self):
        c = self.ready()
        move = self.line.move_ids
        source_quants = self.env['stock.quant'].search([('product_id', '=', self.line.product_id.id),
            ('location_id', '=', move.location_id.id)])
        source_before = sum(source_quants.mapped('quantity'))
        self.assertFalse(self.b._collect(self.code))
        source_quants.invalidate_recordset(['quantity', 'reserved_quantity'])
        self.assertEqual(sum(source_quants.mapped('quantity')), source_before-5)
        self.assertEqual(sum(source_quants.mapped('reserved_quantity')), 0)
        self.assertEqual(self.b.state, 'collected')
        self.assertEqual(move.state, 'done')
        self.assertEqual(move.quantity, 5)
        self.assertEqual(self.line.qty_delivered, 5)
        self.assertEqual(c.state, 'consumed')
        self.assertEqual(self.b.collected_by_id, self.employee)
        self.assertEqual(self.b.completed_picking_ids, move.picking_id)
        self.assertTrue(self.b._collect(self.code))
        self.assertEqual(len(self.events('collected')), 1)
        self.assertEqual(len(self.b.event_ids.filtered(lambda e: e.event_type == 'collected')), 1)
        self.assertNotIn(self.code, self.events('collected').mail_id.body_html)

    def test_t180_t181_t182_wrong_attempts_persist(self):
        c = self.ready()
        for attempt in range(1, 6):
            with self.env.cr.savepoint():
                self.assertTrue(self.b._collect('999999'))
            self.env.flush_all()
            self.env.cr.execute('SELECT failed_attempts FROM gt_pickup_otp WHERE id=%s', [c.id])
            self.assertEqual(self.env.cr.fetchone()[0], attempt)
            self.assertEqual(self.b.state, 'ready')
            self.assertNotEqual(self.line.move_ids.state, 'done')
        self.assertEqual(c.state, 'locked')
        self.assertTrue(self.b._collect(self.code))
        self.assertEqual(c.failed_attempts, 5)

    def test_t184_t185_expiry_without_cron(self):
        c = self.ready()
        with at_time(c.expires_at):
            self.assertTrue(self.b._collect(self.code))
        self.assertEqual(c.state, 'expired')
        self.assertNotEqual(self.line.move_ids.state, 'done')

    def test_t186_t187_t188_t189_t190_t228_regeneration(self):
        old = self.ready()
        with self.assertRaises(AccessError): self.b._regenerate('Customer requested replacement')
        manager_b = self.b.with_user(self.manager)
        self.assertTrue(manager_b._regenerate('Customer requested replacement'))
        with at_time(old.issued_at+timedelta(seconds=61)):
            with patch('odoo.addons.gt_click_collect_slots.models.collection.secrets.randbelow', return_value=8213):
                self.assertFalse(manager_b._regenerate('Customer did not receive the email'))
            self.assertEqual(old.state, 'invalidated')
            self.assertTrue(self.b._collect(self.code))
            self.assertFalse(self.b._collect('008213'))
        self.assertEqual(len(self.events('replacement')), 1)

    def test_t189_bounded_regeneration(self):
        c = self.ready()
        for n in range(1, 4):
            with at_time(c.issued_at+timedelta(seconds=61*n)):
                self.assertFalse(self.b.with_user(self.manager)._regenerate('Customer request'))
        with at_time(c.issued_at+timedelta(seconds=250)):
            self.assertTrue(self.b.with_user(self.manager)._regenerate('Customer request'))
        self.b._op_write({'booking_failed_attempts': 20})
        with at_time(c.issued_at+timedelta(hours=2)):
            self.assertTrue(self.b.with_user(self.manager)._regenerate('Customer request'))

    def test_t191_t206_readiness_invalidation(self):
        c = self.ready()
        self.line.move_ids._do_unreserve()
        self.assertEqual(c.state, 'invalidated')
        self.assertEqual(self.b.state, 'preparing')
        self.assertTrue(self.b._collect(self.code))
        self.assertEqual(self.events('ready').state, 'invalidated')
        self.b.action_reserve_stock()
        self.b.action_complete_checks()
        self.b.action_mark_ready()
        self.assertEqual(self.b.credential_version, 2)

    def test_t192_t229_rescheduling(self):
        c = self.ready()
        self.b.with_user(self.manager)._reschedule(self.slots[1], 'Customer request')
        self.assertEqual(c.state, 'invalidated')
        self.assertTrue(self.b._collect(self.code))
        event = self.events('rescheduled')
        self.assertTrue(event)
        self.assertTrue(event.previous_slot_id)

    def test_t193_t209_t230_cancellation(self):
        c = self.ready()
        self.b.with_user(self.manager)._cancel('Customer cancellation')
        self.assertEqual(c.state, 'invalidated')
        self.assertTrue(self.b._collect(self.code))
        self.assertEqual(len(self.events('cancelled')), 1)

    def test_t194_t210_no_show(self):
        c = self.ready()
        with at_time(self.b.end_datetime+timedelta(minutes=31)):
            self.b.with_user(self.manager)._mark_no_show('Customer did not arrive')
        self.assertEqual(c.state, 'invalidated')
        self.assertTrue(self.b._collect(self.code))

    def test_t195_cross_booking(self):
        self.ready()
        other, line, slots = preparation_fixture(self.env)
        other._op_write({'assigned_user_id': self.employee.id})
        other.location_id.operator_ids += self.employee
        other = other.with_user(self.employee)
        other.action_start_preparation()
        other.action_complete_checks()
        with patch('odoo.addons.gt_click_collect_slots.models.collection.secrets.randbelow', return_value=918237): other.action_mark_ready()
        self.assertTrue(other._collect(self.code))
        self.assertEqual(other._current_credential().failed_attempts, 1)

    def test_t197_t198_unauthorized_location(self):
        self.ready()
        stranger = self.factory.user(login='stranger_collect', sales=True)
        with self.assertRaises(AccessError): self.b.with_user(stranger)._collect(self.code)
        with self.assertRaises(AccessError): self.b.with_user(stranger).action_collect()

    def test_t196_cross_company(self):
        self.ready()
        company = self.factory.company('Other collection company')
        self.employee.company_ids += company
        with self.assertRaises(AccessError):
            self.b.with_context(allowed_company_ids=company.ids)._collect(self.code)

    def test_t207_tracking_change(self):
        c = self.ready()
        self.line.product_id.tracking = 'lot'
        self.assertEqual(c.state, 'invalidated')
        self.assertTrue(self.b._collect(self.code))

    def split_final(self):
        move = self.line.move_ids
        move._do_unreserve()
        move.product_uom_qty = 2
        original = move.picking_id
        second = self.env['stock.picking'].create({'picking_type_id': original.picking_type_id.id,
            'location_id': original.location_id.id, 'location_dest_id': original.location_dest_id.id,
            'partner_id': original.partner_id.id})
        new_move = move.copy({'picking_id': second.id, 'product_uom_qty': 3,
            'move_line_ids': [(5, 0, 0)], 'state': 'draft'})
        new_move._action_confirm(merge=False)
        (move | new_move)._action_assign()
        return original, second

    def test_t218_multiple_final_pickings(self):
        first, second = self.split_final()
        self.ready()
        self.assertFalse(self.b._collect(self.code))
        self.assertEqual((first | second).mapped('state'), ['done', 'done'])
        self.assertEqual(self.line.qty_delivered, 5)
        self.assertEqual(len(self.b.completed_picking_ids), 2)

    def test_t219_later_picking_failure(self):
        first, second = self.split_final()
        c = self.ready()
        cls = type(first)
        original = cls.button_validate
        completed_inside = []
        def validate(picking):
            if picking.id == second.id:
                raise UserError('Isolated native later-operation failure')
            result = original(picking)
            completed_inside.append(picking.state == 'done')
            return result
        with patch.object(cls, 'button_validate', validate):
            self.assertTrue(self.b._collect(self.code))
        self.assertEqual(completed_inside, [True])
        self.assertEqual((first | second).mapped('state'), ['assigned', 'assigned'])
        self.assertEqual(c.state, 'active')
        self.assertEqual(self.line.qty_delivered, 0)
        self.assertFalse(self.events('collected'))

    def test_t217_partial_rejected(self):
        self.ready()
        self.line.move_ids.move_line_ids.quantity = 2
        self.assertTrue(self.b._collect(self.code))
        self.assertNotEqual(self.line.move_ids.state, 'done')

    def test_t242_reminder_reschedule(self):
        start = self.b.start_datetime
        with at_time(start-timedelta(minutes=60)):
            self.env['gt.pickup.booking'].sudo()._cron_collection()
        old_event = self.events('reminder')
        self.b.with_user(self.manager)._reschedule(self.slots[1], 'Customer request')
        self.assertEqual(old_event.state, 'invalidated')
        with at_time(self.b.start_datetime-timedelta(minutes=60)):
            self.env['gt.pickup.booking'].sudo()._cron_collection()
        self.assertEqual(len(self.events('reminder')), 2)

    def test_t208_blocking_exception(self):
        self.ready()
        self.b.with_user(self.manager)._flag_exception('Scheduling review')
        self.assertTrue(self.b._collect(self.code))
        self.assertEqual(self.b._current_credential().state, 'invalidated')

    def test_t211_missing_code(self):
        c = self.ready()
        for code in ('', '4281', '００４２８１', '0042810'):
            self.assertTrue(self.b._collect(code))
        self.assertEqual(c.failed_attempts, 4)

    def test_t212_t213_t214_t215_t216_bypass(self):
        self.ready()
        picking = self.line.move_ids.picking_id.with_user(self.employee)
        for operation in (lambda: picking.button_validate(), lambda: picking._action_done(),
                          lambda: picking.move_ids._action_done(), lambda: picking.move_line_ids._action_done(),
                          lambda: picking.with_context(verified=True, gt_pickup_authorized=True).button_validate(),
                          lambda: picking.move_ids.write({'state': 'done'})):
            with self.assertRaises(ValidationError), self.env.cr.savepoint(): operation()
        self.assertEqual(self.b.state, 'ready')

    def test_t219_t220_t221_t260_atomic_rollback(self):
        c = self.ready()
        cls = type(self.env['stock.picking'])
        original = cls.button_validate
        def complete_then_request_wizard(picking):
            original(picking)
            return {'type': 'ir.actions.act_window', 'res_model': 'stock.backorder.confirmation'}
        with patch.object(cls, 'button_validate', complete_then_request_wizard):
            self.assertTrue(self.b._collect(self.code))
        self.assertEqual(c.state, 'active')
        self.assertEqual(self.b.state, 'ready')
        self.assertNotEqual(self.line.move_ids.state, 'done')
        self.assertEqual(self.line.qty_delivered, 0)
        self.assertFalse(self.events('collected'))
        dashboard = self.env['gt.pickup.dashboard'].with_user(self.employee)
        filters = {'location_id': self.b.location_id.id}
        self.assertEqual(dashboard.get_dashboard(filters)['kpis']['collected'], 0)
        self.assertFalse(self.b._collect(self.code))
        self.assertEqual(dashboard.get_dashboard(filters)['kpis']['collected'], 1)

    def test_t220_unexpected_native_failure(self):
        c = self.ready()
        cls = type(self.env['stock.picking'])
        with patch.object(cls, 'button_validate', side_effect=RuntimeError('Private native diagnostic payload')):
            error = self.b._collect(self.code)
        self.assertTrue(error)
        self.assertNotIn('Private native diagnostic payload', error)
        self.assertEqual(c.state, 'active')
        self.assertNotEqual(self.line.move_ids.state, 'done')
        self.assertFalse(self.events('collected'))

    def test_t252_native_retry_propagates(self):
        from psycopg2.errors import SerializationFailure
        c = self.ready()
        with patch.object(type(self.env['stock.picking']), 'button_validate', side_effect=SerializationFailure()):
            with self.assertRaises(SerializationFailure):
                self.b._collect(self.code)
        self.assertEqual(c.state, 'active')
        self.assertNotEqual(self.line.move_ids.state, 'done')

    def test_t226_booking_notification(self):
        event = self.events('booking')
        self.assertEqual(len(event), 1)
        self.assertNotIn(self.code, event.mail_id.body_html or '')

    def test_t227_t233_t238_t239_email_privacy(self):
        self.ready()
        event = self.events('ready')
        self.assertIn(self.code, event.mail_id.body_html)
        self.assertTrue(event.mail_id.gt_pickup_private)
        self.assertFalse(event.mail_id.is_notification)
        messages = self.env['mail.message'].sudo().search([('model', '=', 'sale.order'), ('res_id', '=', self.b.sale_order_id.id)])
        self.assertFalse(messages.filtered(lambda m: self.code in (m.body or '')))
        self.assertFalse(self.b.event_ids.filtered(lambda e: self.code in (e.details or '')))
        self.line.move_ids._do_unreserve()
        self.assertEqual(event.mail_id.state, 'cancel')
        self.assertNotIn(self.code, event.mail_id.body_html)

    def test_t234_t235_failure_retry(self):
        self.ready()
        event = self.events('ready')
        with patch.object(type(self.env['ir.mail_server']), '_connect__', side_effect=OSError('Isolated SMTP unavailable')):
            event.mail_id.sudo().send()
        self.assertEqual(event.mail_id.state, 'exception')
        self.env['gt.pickup.notification'].sudo()._cron_notifications()
        self.assertEqual(event.state, 'failed')
        self.assertEqual(self.b.state, 'ready')
        self.assertFalse(event.with_user(self.manager).action_retry())
        ordinary = self.events('booking')
        # A completed booking-confirmation email cannot be queued a second time.
        ordinary._update({'state': 'failed'})
        for _ in range(3):
            ordinary.with_user(self.manager).action_retry()
            ordinary._update({'state': 'failed'})
        self.assertEqual(ordinary.retry_count, 3)
        self.assertFalse(ordinary.with_user(self.manager).action_retry())

    def test_notification_secure_recovery(self):
        c = self.ready()
        old = self.events('ready')
        with patch.object(type(self.env['ir.mail_server']), '_connect__', side_effect=OSError('Isolated SMTP unavailable')):
            old.mail_id.sudo().send()
        self.env['gt.pickup.notification'].sudo()._cron_notifications()
        with at_time(c.issued_at+timedelta(seconds=61)):
            self.assertFalse(self.b.with_user(self.manager)._regenerate('Customer did not receive email'))
            replacement = self.events('replacement')
            self.assertTrue(replacement._eligible())
            self.assertTrue(list(replacement.mail_id._split_by_mail_configuration()))
            with patch.object(type(self.env['ir.mail_server']), '_connect__', return_value=MagicMock()) as connection, \
                    patch.object(type(self.env['ir.mail_server']), 'send_email', return_value='<isolated-test@example.invalid>') as delivery, \
                    patch.object(type(self.env['ir.mail_server']), '_disable_send', return_value=False):
                replacement.mail_id.sudo().send()
            self.assertTrue(connection.called)
            self.assertTrue(delivery.called)
            self.assertEqual(replacement.mail_id.state, 'sent')
            self.env['gt.pickup.notification'].sudo()._cron_notifications()
        self.assertEqual(replacement.state, 'processed')
        self.assertFalse(replacement.mail_id)
        self.assertEqual(old.state, 'invalidated')
        self.assertEqual(c.state, 'invalidated')
        self.assertEqual(self.b.state, 'ready')

    def test_t235_scheduled_bounded_retry(self):
        event = self.events('booking')
        if event.state == 'failed':
            self.assertTrue(event.with_user(self.manager).action_retry())
        self.assertEqual(event.state, 'queued')
        mail_id = event.mail_id.id
        now = fields.Datetime.now()
        for cycle in range(5):
            instant = now+timedelta(minutes=16*cycle)
            with at_time(instant):
                if event.state == 'queued':
                    with patch.object(type(self.env['ir.mail_server']), '_connect__', side_effect=OSError('Isolated SMTP unavailable')):
                        event.mail_id.sudo().send()
                self.env['gt.pickup.notification'].sudo()._cron_notifications()
                self.assertEqual(event.state, 'failed')
                previous = event.retry_count
            with at_time(instant+timedelta(minutes=16)):
                self.env['gt.pickup.notification'].sudo()._cron_notifications()
                self.assertEqual(event.retry_count, min(3, previous+1))
                self.assertEqual(event.state, 'queued' if previous < 3 else 'failed')
                self.assertEqual(event.mail_id.id, mail_id)
        self.assertEqual(event.retry_count, 3)

    def test_t236_missing_recipient(self):
        self.b.sale_order_id.partner_id.sudo().email = False
        self.ready()
        event = self.events('ready')
        self.assertEqual(event.state, 'failed')
        self.assertFalse(event.mail_id)
        self.assertTrue(event.failure_reason)
        self.assertEqual(self.b.state, 'ready')

    def test_t240_t241_t243_t244_t257_reminders(self):
        start = self.b.start_datetime
        with at_time(start-timedelta(minutes=60)):
            self.env['gt.pickup.booking'].sudo()._cron_collection()
            self.env['gt.pickup.booking'].sudo()._cron_collection()
        events = self.events('reminder')
        self.assertEqual(len(events), 1)
        self.assertIn('Preparation is ongoing', events.mail_id.body_html)
        self.b.with_user(self.manager)._cancel('Customer request')
        self.assertEqual(events.state, 'invalidated')
        with at_time(start+timedelta(minutes=1)):
            self.env['gt.pickup.booking'].sudo()._cron_collection()
        self.assertEqual(len(self.events('reminder')), 1)

    def test_t249_portal_safe_status(self):
        self.assertEqual(self.b._customer_pickup_status(), 'Pickup Scheduled')
        self.ready()
        self.assertEqual(self.b._customer_pickup_status(), 'Ready for Collection')
        self.assertFalse(self.b._collect(self.code))
        self.assertEqual(self.b._customer_pickup_status(), 'Collected')

    def test_t250_wizard_no_plaintext_storage(self):
        self.ready()
        wizard = self.env['gt.pickup.collect.wizard'].with_user(self.employee).create({'booking_id': self.b.id})
        wizard.action_verify_collect(self.code)
        self.assertFalse(wizard.code)
        self.assertEqual(self.b.state, 'collected')
        self.env.cr.execute("SELECT column_name FROM information_schema.columns WHERE table_name='gt_pickup_collect_wizard'")
        self.assertNotIn('code', [row[0] for row in self.env.cr.fetchall()])

    def test_t250_other_operator_wizard_protected(self):
        self.ready()
        wizard = self.env['gt.pickup.collect.wizard'].with_user(self.manager).create({'booking_id': self.b.id})
        with self.assertRaises(AccessError): wizard.with_user(self.employee).action_verify_collect(self.code)
        other, _line, _slots = preparation_fixture(self.env)
        with self.assertRaises(AccessError):
            self.env['gt.pickup.collect.wizard'].with_user(self.employee).create({'booking_id': other.id})
        own = self.env['gt.pickup.collect.wizard'].with_user(self.employee).create({'booking_id': self.b.id})
        with self.assertRaises(AccessError): own.write({'booking_id': other.id})
        self.b.location_id.sudo().operator_ids = False
        with self.assertRaises(AccessError): own.read(['partner_id'])

    def test_t256_audit_immutable(self):
        self.ready()
        with self.assertRaises(AccessError): self.b.event_ids[:1].write({'details': 'changed'})
        with self.assertRaises(AccessError): self.b.event_ids[:1].unlink()

    def test_t258_rotation(self):
        c = self.ready()
        with patch.dict(os.environ, {'GT_PICKUP_OTP_SECRET': 'different-key-material-for-isolated-test-only'}):
            self.assertTrue(self.b._collect(self.code))
        self.assertEqual(c.state, 'invalidated')
        self.assertNotEqual(self.line.move_ids.state, 'done')

    def test_t233_obsolete_native_send_suppressed(self):
        self.ready()
        event = self.events('ready')
        mail = event.mail_id
        self.line.move_ids._do_unreserve()
        with patch.object(type(self.env['ir.mail_server']), '_connect__') as connect:
            mail.sudo().send()
        connect.assert_not_called()
        self.assertEqual(mail.state, 'cancel')

    def test_t244_preparation_delay_reminder(self):
        self.b._set_issue('Retailer preparation delay')
        with at_time(self.b.start_datetime-timedelta(minutes=60)):
            self.env['gt.pickup.booking'].sudo()._cron_collection()
        body = self.events('reminder').mail_id.body_html
        self.assertIn('wait for confirmation before travelling', body)
        self.assertNotIn('Your order is ready for collection', body)

    def test_t259_sanitized_logs(self):
        messages = []
        class Capture(logging.Handler):
            def emit(self, record):
                messages.append(record.getMessage())
        capture = Capture()
        root = logging.getLogger()
        root.addHandler(capture)
        try:
            c = self.ready()
            self.b._collect('999999')
            self.b._collect(self.code)
        finally:
            root.removeHandler(capture)
        content = '\n'.join(messages)
        for private in (self.code, c.digest, c.salt, os.environ['GT_PICKUP_OTP_SECRET']):
            self.assertNotIn(private, content)
