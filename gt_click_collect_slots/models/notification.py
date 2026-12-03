"""Idempotent pickup events and narrowly protected native mail queue integration."""
from datetime import timedelta
from odoo import api, fields, models
from odoo.exceptions import AccessError
from odoo.tools import email_normalize, format_datetime


class Notification(models.Model):
    _name = 'gt.pickup.notification'
    _description = 'Pickup customer notification processing'
    _order = 'id desc'

    booking_id = fields.Many2one('gt.pickup.booking', required=True, ondelete='restrict', index=True)
    company_id = fields.Many2one(related='booking_id.company_id', store=True, index=True)
    location_id = fields.Many2one(related='booking_id.location_id', store=True)
    kind = fields.Selection([(s, s.title()) for s in ('booking', 'rescheduled', 'ready', 'reminder', 'replacement', 'cancelled', 'collected', 'review')], required=True)
    business_key = fields.Char(required=True)
    recipient_id = fields.Many2one('res.partner', required=True, ondelete='restrict')
    mail_id = fields.Many2one('mail.mail', ondelete='set null', groups='base.group_system')
    credential_id = fields.Many2one('gt.pickup.otp', ondelete='restrict', groups='base.group_system')
    previous_slot_id = fields.Many2one('gt.pickup.slot', ondelete='restrict')
    slot_id = fields.Many2one('gt.pickup.slot', required=True)
    created_at = fields.Datetime(default=fields.Datetime.now, required=True)
    last_attempt = fields.Datetime()
    state = fields.Selection([(s, s.replace('_', ' ').title()) for s in ('created', 'queued', 'processed', 'failed', 'retry_pending', 'invalidated', 'disabled')], required=True, default='created', index=True)
    failure_reason = fields.Char()
    retry_count = fields.Integer(default=0)
    processed_at = fields.Datetime(index=True)
    _event_unique = models.Constraint('UNIQUE(booking_id,kind,business_key)', 'Notification event already exists.')

    @api.model_create_multi
    def create(self, values):
        raise AccessError('Use the pickup notification service.')

    def write(self, values):
        raise AccessError('Notification history is managed by the notification service.')

    def unlink(self):
        raise AccessError('Notification history is retained.')

    def _update(self, values):
        return super(Notification, self.sudo()).write(values)

    @api.model
    def _queue(self, booking, kind, key, credential=None, code=None, previous_slot=None):
        """Caller holds booking mutex. Render once; plaintext exists only in protected native mail."""
        service = self.sudo()
        existing = service.search([('booking_id', '=', booking.id), ('kind', '=', kind), ('business_key', '=', key)], limit=1)
        if existing:
            return existing
        event = super(Notification, service).create({'booking_id': booking.id, 'kind': kind,
            'business_key': key, 'recipient_id': booking.sale_order_id.partner_id.id,
            'credential_id': credential.id if credential else False,
            'slot_id': booking.slot_id.id, 'previous_slot_id': previous_slot.id if previous_slot else False})
        booking._event('notification_created', booking.state, booking.state, reason=f'{kind}: event {event.id}')
        if not booking.location_id.notifications_enabled:
            event._update({'state': 'disabled'})
        else:
            event._make_mail(code=code)
        return event

    def _make_mail(self, code=None):
        self.ensure_one()
        b = self.booking_id
        recipient = email_normalize(self.recipient_id.email or '')
        sender = email_normalize(b.location_id.notification_sender or b.company_id.email or '')
        if not recipient or not sender:
            self._fail('Missing or invalid customer email or notification sender.')
            return
        if self.credential_id and not code:
            self._fail('Collection code cannot be recovered. Use authorized code replacement.')
            return
        template = self.env.ref('gt_click_collect_slots.mail_pickup_' + self.kind).sudo()
        # Native template rendering, no message_post and no follower notification.
        mail_id = template.with_context(lang=self.recipient_id.lang, pickup_code=code or '').send_mail(
            self.id, force_send=False, email_values={'email_to': recipient, 'recipient_ids': [(5, 0, 0)],
                'email_from': sender, 'model': 'gt.pickup.otp' if self.credential_id else self._name,
                'res_id': self.credential_id.id if self.credential_id else self.id,
                'gt_pickup_private': True, 'auto_delete': False})
        self._update({'mail_id': mail_id, 'state': 'queued', 'failure_reason': False, 'last_attempt': fields.Datetime.now()})

    def _fail(self, reason):
        if self.state != 'failed' or self.failure_reason != reason:
            self._update({'state': 'failed', 'failure_reason': reason, 'last_attempt': fields.Datetime.now()})
            self.booking_id._event('notification_failed', '', '', reason=f'{self.kind}: {reason}')
        manager = self.location_id.manager_id
        summary = 'Pickup notification review: ' + self.booking_id.name
        if manager and manager.active and not self.booking_id.sale_order_id.sudo().activity_ids.filtered(lambda a: a.summary == summary):
            self.booking_id.sale_order_id.sudo().activity_schedule('mail.mail_activity_data_todo',
                user_id=manager.id, summary=summary, note='Review sanitized pickup notification failures in the pickup operations desk.')

    def _eligible(self):
        self.ensure_one()
        b = self.booking_id
        if self.state in ('invalidated', 'disabled', 'processed'):
            return False
        if not b.location_id.notifications_enabled:
            return False
        if self.credential_id:
            c = self.credential_id
            c.invalidate_recordset()
            from .collection import verification_key
            import hashlib
            try:
                key_version = hashlib.sha256(verification_key()).hexdigest()[:16]
            except Exception:
                return False
            return (b.state == 'ready' and c.state == 'active' and c.version == b.credential_version
                    and c.issued_at <= fields.Datetime.now() < c.expires_at and c.key_version == key_version)
        if self.kind in ('booking', 'rescheduled', 'reminder'):
            return (b.state in ('booked', 'preparing', 'ready') and b.slot_id == self.slot_id
                    and (self.kind != 'reminder' or fields.Datetime.now() < b.start_datetime))
        return ((self.kind == 'collected' and b.state == 'collected')
                or (self.kind == 'cancelled' and b.state == 'cancelled')
                or (self.kind == 'review' and (b.exception or b.sale_order_id.gt_pickup_exception)))

    def _cancel_mail(self):
        if self.mail_id and self.mail_id.state != 'sent':
            self.mail_id.sudo().write({'state': 'cancel', 'body_html': '', 'body': '', 'failure_reason': False})

    @api.model
    def _obsolete(self, booking, credential=None):
        domain = [('booking_id', '=', booking.id), ('state', 'in', ['created', 'queued', 'failed', 'retry_pending'])]
        if credential:
            domain += [('credential_id', '=', credential.id)]
        for event in self.sudo().search(domain):
            if credential or not event._eligible():
                event._cancel_mail()
                event._update({'state': 'invalidated', 'failure_reason': False})

    def action_retry(self):
        self.ensure_one()
        self.check_access('read')
        self.booking_id._op_authorize(manager=True)
        self.booking_id._op_lock()
        return self.sudo()._retry()

    def _retry(self):
        if self.state != 'failed' or self.retry_count >= 3:
            return False
        if self.credential_id:
            # Do not expose or recover a stored email body to resend an OTP.
            return False
        if not self._eligible():
            self._cancel_mail()
            self._update({'state': 'invalidated'})
            return False
        self._update({'retry_count': self.retry_count+1, 'state': 'retry_pending', 'last_attempt': fields.Datetime.now()})
        self.booking_id._event('notification_retried', '', '', reason=f'{self.kind}: retry {self.retry_count}')
        if self.mail_id:
            self.mail_id.sudo().action_retry()
            self._update({'state': 'queued', 'failure_reason': False})
        else:
            self._make_mail()
        return True

    @api.model
    def _cron_notifications(self, batch_size=100):
        if not self.env.su:
            raise AccessError('System service required.')
        events = self.sudo().search([('state', 'in', ['created', 'queued', 'retry_pending', 'failed'])],
            order='processed_at asc nulls first,id', limit=min(max(batch_size, 1), 500))
        for event in events:
            b = event.booking_id.with_company(event.company_id)
            b._op_lock()
            event.invalidate_recordset()
            if not event._eligible():
                event._cancel_mail()
                event._update({'state': 'invalidated'})
            elif event.mail_id.state == 'sent':
                event._update({'state': 'processed', 'failure_reason': False})
                # Keep durable event metadata; remove native mail and delegated body.
                event.mail_id.sudo().unlink()
                event._update({'mail_id': False})
            elif event.mail_id.state == 'cancel':
                event._update({'state': 'invalidated', 'failure_reason': False})
            elif not event.mail_id and event.state != 'failed':
                event._fail('Outgoing mail is unavailable. Review recipient configuration; securely replace collection codes.')
            elif event.mail_id.state == 'exception' and event.state != 'failed':
                event._fail('Native mail processing failed. Review outgoing mail configuration; replace secret codes securely.')
            elif event.state == 'failed' and event.retry_count < 3 and not event.credential_id and event.last_attempt < fields.Datetime.now()-timedelta(minutes=15):
                event._retry()
            event._update({'processed_at': fields.Datetime.now()})


class Booking(models.Model):
    _inherit = 'gt.pickup.booking'

    def _customer_collected_time(self):
        self.ensure_one()
        return format_datetime(self.env, self.collected_datetime, tz=self.location_id.timezone) if self.collected_datetime else ''

    def _customer_pickup_status(self):
        self.ensure_one()
        if self.company_id != self.sale_order_id.company_id:
            return self.env._('Pickup Requires Review')
        if self.state == 'collected':
            return self.env._('Collected')
        if self.state in ('cancelled', 'expired'):
            return self.env._('Cancelled')
        if self.exception or self.sale_order_id.gt_pickup_exception or self.preparation_issue:
            return self.env._('Pickup Requires Review')
        if self.overdue or self.state == 'no_show':
            return self.env._('Pickup Overdue')
        return {'ready': self.env._('Ready for Collection'), 'preparing': self.env._('Preparing Your Order')}.get(self.state, self.env._('Pickup Scheduled'))

    @api.model
    def _cron_collection(self, batch_size=100):
        if not self.env.su:
            raise AccessError('System service required.')
        now = fields.Datetime.now()
        from .collection import verification_key
        import hashlib
        from odoo.exceptions import ValidationError
        try:
            key_version = hashlib.sha256(verification_key()).hexdigest()[:16]
        except ValidationError:
            key_version = False
        due = [('expires_at', '<=', now)]
        if key_version:
            due = ['|', ('expires_at', '<=', now), ('key_version', '!=', key_version)]
        credentials = self.env['gt.pickup.otp'].sudo().search([('state', 'in', ['active', 'locked'])] + due,
            order='expires_at,id', limit=min(max(batch_size, 1), 500))
        for credential in credentials:
            b = credential.booking_id.with_company(credential.company_id)
            b._op_lock()
            credential.invalidate_recordset()
            if key_version and credential.key_version != key_version:
                credential._revoke('Verification key rotated')
            if credential.state in ('active', 'locked') and credential.expires_at <= now:
                credential._update({'state': 'expired'})
                b._event('credential_expired', b.state, b.state, reason=f'Credential version {credential.version}')
                self.env['gt.pickup.notification']._obsolete(b, credential)
        # Bound the UTC lookahead by the validated maximum reminder lead time.
        candidates = self.sudo().search([('state', 'in', ['booked', 'preparing', 'ready']),
            ('start_datetime', '>', now), ('start_datetime', '<=', now+timedelta(days=1))],
            order='operations_checked_at,id', limit=min(max(batch_size, 1), 500))
        for booking in candidates:
            b = booking.with_company(booking.company_id)
            b._op_lock()
            if (b.state in ('booked', 'preparing', 'ready') and now < b.start_datetime
                    <= now+timedelta(minutes=b.location_id.reminder_minutes)):
                self.env['gt.pickup.notification']._queue(b, 'reminder', f'slot:{b.slot_id.id}')
            b._op_write({'operations_checked_at': now})


class Message(models.Model):
    _inherit = 'mail.message'

    gt_pickup_private = fields.Boolean(default=False, readonly=True, index=True)

    @api.model_create_multi
    def create(self, values):
        if not self.env.su and any(v.get('gt_pickup_private') for v in values):
            raise AccessError('Private pickup mail is service-managed.')
        return super().create(values)

    def write(self, values):
        if not self.env.su and 'gt_pickup_private' in values:
            raise AccessError('Private pickup mail is service-managed.')
        return super().write(values)


class Mail(models.Model):
    _inherit = 'mail.mail'

    def send(self, auto_commit=False, raise_exception=False, post_send_callback=None):
        # Native worker may hold an old list of queued mail IDs. Recheck while
        # holding the SAME order mutex as cancellation/regeneration/collection.
        self.check_access('write')
        events = self.env['gt.pickup.notification'].sudo().search([('mail_id', 'in', self.ids)])
        managed_ids = set(events.mail_id.ids)
        for event in events.sorted(lambda e: (e.booking_id.sale_order_id.id, e.id)):
            event.booking_id.with_company(event.company_id)._op_lock()
            event.invalidate_recordset()
            mail = event.mail_id
            mail.invalidate_recordset()
            if not event._eligible():
                event._cancel_mail()
                event._update({'state': 'invalidated'})
            elif mail.state == 'outgoing':
                # Native auto_commit may release the mutex after THIS message.
                # Acquire the next booking's mutex only when its message is sent.
                super(Mail, mail).send(auto_commit=auto_commit, raise_exception=raise_exception,
                                       post_send_callback=post_send_callback)
        ordinary = self.filtered(lambda m: m.id not in managed_ids)
        return super(Mail, ordinary).send(auto_commit=auto_commit, raise_exception=raise_exception,
                                         post_send_callback=post_send_callback)
