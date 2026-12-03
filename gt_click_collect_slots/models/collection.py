"""Order-specific credentials and atomic native collection. No public bypass flag."""
from contextvars import ContextVar
from datetime import timedelta
import hashlib
import hmac
import os
import re
import secrets

from odoo import api, fields, models
from odoo.exceptions import AccessError, ConcurrencyError, UserError, ValidationError
from odoo.sql_db import PG_CONCURRENCY_EXCEPTIONS_TO_RETRY
from .utils import safe_reason

# This value is Python-only, scoped to the current call and exact database cursor.
# Neither an RPC context nor another database transaction can manufacture it.
_HANDOVER = ContextVar('gt_pickup_handover', default=None)


def authorized(records, kind):
    capability = _HANDOVER.get()
    return bool(capability and capability['cr'] is records.env.cr
                and set(records.ids) <= capability[kind])


def verification_key():
    value = os.environ.get('GT_PICKUP_OTP_SECRET', '')
    if len(value.encode()) < 32:
        raise ValidationError('Collection verification is not configured. Contact the system administrator.')
    return value.encode()


def authorize_wizard_values(env, values, manager=False):
    if {'create_uid', 'create_date', 'write_uid', 'write_date'}.intersection(values):
        raise AccessError('Wizard ownership cannot be supplied or changed.')
    booking_id = values.get('booking_id') or env.context.get('default_booking_id')
    booking = env['gt.pickup.booking'].browse(booking_id).exists()
    if not booking:
        raise ValidationError('Choose an authorized pickup booking.')
    booking._op_authorize(manager=manager)


class Location(models.Model):
    _inherit = 'gt.pickup.location'

    otp_max_attempts = fields.Integer(default=5, required=True)
    otp_cooldown_seconds = fields.Integer(default=60, required=True)
    otp_hourly_limit = fields.Integer(default=3, required=True)
    otp_max_hours = fields.Integer(default=72, required=True,
        help='Absolute lifetime cap for codes issued well before the pickup slot.')
    reminder_minutes = fields.Integer(default=120, required=True)
    notifications_enabled = fields.Boolean(default=True)
    notification_sender = fields.Char(help='Optional sender address accepted by your native outgoing mail server.')

    @api.constrains('otp_max_attempts', 'otp_cooldown_seconds', 'otp_hourly_limit',
                    'otp_max_hours', 'reminder_minutes', 'notification_sender')
    def _validate_collection_policy(self):
        from odoo.tools import email_normalize
        for loc in self:
            if not (1 <= loc.otp_max_attempts <= 10 and 60 <= loc.otp_cooldown_seconds <= 3600
                    and 1 <= loc.otp_hourly_limit <= 3 and 1 <= loc.otp_max_hours <= 168
                    and 0 <= loc.reminder_minutes <= 1440):
                raise ValidationError('Use 1–10 attempts, 60–3600 seconds cooldown, 1–3 replacements/hour, 1–168 hours lifetime and 0–1440 reminder minutes.')
            if loc.notification_sender and not email_normalize(loc.notification_sender):
                raise ValidationError('Enter a valid notification sender email address.')


class Credential(models.Model):
    _name = 'gt.pickup.otp'
    _description = 'Restricted collection credential'
    _order = 'version desc'

    company_id = fields.Many2one('res.company', required=True, index=True)
    booking_id = fields.Many2one('gt.pickup.booking', required=True, ondelete='restrict', index=True)
    version = fields.Integer(required=True)
    digest = fields.Char(required=True, groups='base.group_system')
    salt = fields.Char(required=True, groups='base.group_system')
    key_version = fields.Char(required=True, groups='base.group_system')
    issued_at = fields.Datetime(required=True, index=True)
    expires_at = fields.Datetime(required=True, index=True)
    failed_attempts = fields.Integer(default=0)
    max_attempts = fields.Integer(required=True)
    last_failed_at = fields.Datetime()
    locked_at = fields.Datetime()
    consumed_at = fields.Datetime()
    invalidated_at = fields.Datetime()
    invalidation_reason = fields.Char()
    issued_by_id = fields.Many2one('res.users', required=True)
    is_replacement = fields.Boolean(default=False, readonly=True)
    state = fields.Selection([(s, s.title()) for s in ('active', 'locked', 'expired', 'invalidated', 'consumed')], required=True, index=True)
    _version_unique = models.Constraint('UNIQUE(booking_id,version)', 'Credential version already exists.')
    _expiry_check = models.Constraint('CHECK(expires_at > issued_at AND max_attempts BETWEEN 1 AND 10 AND failed_attempts >= 0)', 'Invalid credential policy.')

    def init(self):
        self.env.cr.execute("CREATE UNIQUE INDEX IF NOT EXISTS gt_pickup_otp_active_unique ON gt_pickup_otp(booking_id) WHERE state='active'")

    @api.model_create_multi
    def create(self, values):
        raise AccessError('Credentials are managed by the private collection service.')

    def write(self, values):
        raise AccessError('Credentials cannot be edited directly.')

    def unlink(self):
        raise AccessError('Credential history is retained.')

    def _update(self, values):
        return super(Credential, self.sudo()).write(values)

    @api.model
    def _create_credential(self, values):
        return super(Credential, self.sudo()).create(values)

    def _digest_for(self, code, key):
        self.ensure_one()
        context = f'{self.company_id.id}:{self.booking_id.id}:{self.version}:{self.salt}:{code}'
        return hmac.new(key, context.encode(), hashlib.sha256).hexdigest()

    def _revoke(self, reason):
        for credential in self.filtered(lambda c: c.state in ('active', 'locked', 'expired')):
            credential._update({'state': 'invalidated', 'invalidated_at': fields.Datetime.now(),
                                'invalidation_reason': reason})
            # Partial unique index observes SQL, not deferred ORM writes.
            credential.flush_recordset(['state'])
            credential.booking_id._event('credential_invalidated', '', '', reason=f'Credential version {credential.version}: {reason}')
            self.env['gt.pickup.notification']._obsolete(credential.booking_id, credential)


class Booking(models.Model):
    _inherit = 'gt.pickup.booking'

    credential_status = fields.Char(compute='_compute_collection_status')
    credential_expiry = fields.Datetime(compute='_compute_collection_status')
    notification_status = fields.Char(compute='_compute_collection_status')
    collected_by_id = fields.Many2one('res.users', readonly=True)
    completed_picking_ids = fields.Many2many('stock.picking', 'gt_pickup_completed_picking_rel', readonly=True)
    collection_verified = fields.Boolean(readonly=True)
    credential_version = fields.Integer(default=0, readonly=True)
    booking_failed_attempts = fields.Integer(default=0, readonly=True)
    notification_ids = fields.One2many('gt.pickup.notification', 'booking_id', readonly=True)

    def _compute_collection_status(self):
        for booking in self:
            booking.check_access('read')
            credential = booking._current_credential()
            status = credential.state if credential else 'missing'
            if credential and status == 'active' and credential.expires_at <= fields.Datetime.now():
                status = 'expired'
            booking.credential_status = status
            booking.credential_expiry = credential.expires_at
            events = self.env['gt.pickup.notification'].sudo().search([('booking_id', '=', booking.id)], order='id desc', limit=1)
            booking.notification_status = events.state or 'none'

    def _current_credential(self):
        self.ensure_one()
        return self.env['gt.pickup.otp'].sudo().search([('booking_id', '=', self.id),
            ('version', '=', self.credential_version)], limit=1)

    def _issue_credential(self, replacement=False):
        self.ensure_one()
        if self.state != 'ready' or self._commitment_error() or not self._checks_valid():
            raise ValidationError('A valid ready booking is required to issue a collection code.')
        key = verification_key()
        now = fields.Datetime.now()
        expiry = min(self.end_datetime + timedelta(minutes=self.location_id.grace_minutes),
                     now + timedelta(hours=self.location_id.otp_max_hours))
        if expiry <= now:
            raise ValidationError('The collection window has ended. Review and reschedule this booking before issuing a code.')
        previous = self._current_credential()
        previous._revoke('Replaced by a new credential')
        version = self.credential_version + 1
        self._op_write({'credential_version': version})
        history = self.env['gt.pickup.otp'].sudo().search([('booking_id', '=', self.id)])
        if len(history) >= 100:
            raise ValidationError('Collection code issuance limit reached. Review this booking with the system administrator.')
        for _attempt in range(20):
            code = f'{secrets.randbelow(1000000):06d}'
            if not any(c.key_version == hashlib.sha256(key).hexdigest()[:16]
                       and hmac.compare_digest(c.digest, c._digest_for(code, key)) for c in history):
                break
        else:
            raise ValidationError('A new collection code could not be generated. Contact the system administrator.')
        credential = self.env['gt.pickup.otp']._create_credential({
            'booking_id': self.id, 'company_id': self.company_id.id, 'version': version,
            'salt': secrets.token_hex(32), 'digest': 'pending',
            'key_version': hashlib.sha256(key).hexdigest()[:16], 'issued_at': now,
            'expires_at': expiry, 'max_attempts': self.location_id.otp_max_attempts,
            'issued_by_id': self.env.uid, 'is_replacement': replacement, 'state': 'active'})
        credential._update({'digest': credential._digest_for(code, key)})
        self._event('credential_issued', self.state, self.state, reason=f'Credential version {version}')
        self.env['gt.pickup.notification']._queue(self, 'replacement' if replacement else 'ready',
            f'credential:{version}', credential=credential, code=code)
        return credential

    def _after_ready(self):
        super()._after_ready()
        self._issue_credential()

    def _after_readiness_invalidated(self):
        super()._after_readiness_invalidated()
        self._current_credential()._revoke('Readiness or booking invalidated')

    def _event(self, kind, previous, new, old_slot=None, reason=None):
        result = super()._event(kind, previous, new, old_slot=old_slot, reason=reason)
        notification = {'confirmed': 'booking', 'rescheduled': 'rescheduled',
                        'cancelled': 'cancelled', 'exception': 'review'}.get(kind)
        if notification in ('booking', 'rescheduled', 'cancelled') and not self.booked_datetime:
            notification = None
        if notification:
            event = self.env['gt.pickup.event'].sudo().search([('booking_id', '=', self.id)], order='id desc', limit=1)
            self.env['gt.pickup.notification']._obsolete(self)
            self.env['gt.pickup.notification']._queue(self, notification, f'audit:{event.id}', previous_slot=old_slot)
        return result

    def _regenerate(self, reason):
        self._op_authorize(manager=True)
        self._op_lock()
        if not safe_reason(reason):
            raise ValidationError('Enter a reason for replacing the collection code.')
        if self.state != 'ready' or not self._recheck() or not self._checks_valid():
            return 'The booking must be fully ready before a replacement can be issued.'
        now = fields.Datetime.now()
        credential = self._current_credential()
        if credential and now < credential.issued_at + timedelta(seconds=self.location_id.otp_cooldown_seconds):
            return 'Wait for the collection code replacement cooldown.'
        recent = self.env['gt.pickup.otp'].sudo().search_count([
            ('booking_id', '=', self.id), ('is_replacement', '=', True),
            ('issued_at', '>', now-timedelta(hours=1))])
        if recent >= self.location_id.otp_hourly_limit or self.booking_failed_attempts >= 20:
            return 'Collection security limit reached. Contact the system administrator for review.'
        self._issue_credential(replacement=True)
        self._event('credential_regenerated', 'ready', 'ready',
                    reason=re.sub(r'(?<![0-9])[0-9]{6}(?![0-9])', '[redacted]', safe_reason(reason)))
        return False

    def _collect(self, code):
        """Private service. Expected rejections RETURN so attempt writes survive RPC."""
        self._op_authorize()
        self._op_lock()
        if self.state == 'collected':
            return 'This order has already been collected. Review the recorded collection history.'
        if self.state in ('cancelled', 'no_show'):
            return 'This booking is cancelled or marked no-show and cannot be collected.'
        if self.state != 'ready':
            return 'This booking is not available for collection. Review its current status.'
        if not self._recheck() or not self._checks_valid() or self._commitment_error():
            return 'Stock or booking readiness changed. Resolve preparation before collection.'
        credential = self._current_credential()
        if not credential or credential.state != 'active':
            return 'A current active collection code is required. Ask a pickup manager to review.'
        self.env.cr.execute('SELECT id FROM gt_pickup_otp WHERE id=%s FOR UPDATE', [credential.id])
        credential.invalidate_recordset()
        now = fields.Datetime.now()
        key = verification_key()
        if credential.key_version != hashlib.sha256(key).hexdigest()[:16]:
            credential._revoke('Verification key rotated')
            return 'The collection code must be replaced after a security configuration change.'
        if credential.issued_at > now or credential.expires_at <= now:
            credential._update({'state': 'expired'})
            self._event('credential_expired', 'ready', 'ready', reason=f'Credential version {credential.version}')
            self.env['gt.pickup.notification']._obsolete(self, credential)
            return 'The collection code has expired. Ask a pickup manager for a replacement.'
        if credential.failed_attempts >= credential.max_attempts or self.booking_failed_attempts >= 20:
            return 'Collection verification is locked. Ask a pickup manager to review.'
        self._event('collection_attempted', 'ready', 'ready')
        if not isinstance(code, str) or not re.fullmatch(r'[0-9]{6}', code) or not hmac.compare_digest(credential.digest, credential._digest_for(code, key)):
            attempts = credential.failed_attempts + 1
            locked = attempts >= credential.max_attempts
            credential._update({'failed_attempts': attempts, 'last_failed_at': now,
                'state': 'locked' if locked else 'active', 'locked_at': now if locked else False})
            self._op_write({'booking_failed_attempts': self.booking_failed_attempts + 1})
            self._event('verification_failed', 'ready', 'ready', reason=f'Credential version {credential.version}; attempt {attempts}')
            if locked:
                self._event('credential_locked', 'ready', 'ready')
                self.env['gt.pickup.notification']._obsolete(self, credential)
            return 'Collection code not accepted.' + (' Verification is locked; ask a pickup manager to review.' if locked else ' Check the customer-provided code.')
        _rows, _upstream, pickings, errors = self._stock_evidence()
        if errors or not pickings or any(p.state != 'assigned' for p in pickings):
            return 'Resolve native inventory preparation before collecting the full order.'
        moves = pickings.move_ids.filtered(lambda m: m.state != 'cancel')
        if any(m.uom_id.compare(m.quantity, m.product_uom_qty) != 0 for m in moves):
            return 'Full collection quantities are required. Partial collection is unsupported.'
        capability = {'cr': self.env.cr, 'orders': set(self.sale_order_id.ids),
                      'pickings': set(pickings.ids), 'moves': set(moves.ids)}
        try:
            with self.env.cr.savepoint():
                token = _HANDOVER.set(capability)
                try:
                    # Native stock/sale permissions are deliberately retained.
                    for picking in pickings.sorted('id'):
                        result = picking.with_context({}).with_company(self.company_id).button_validate()
                        if isinstance(result, dict) or picking.state != 'done':
                            raise UserError('Additional native inventory input is required.')
                    if any(m.state != 'done' or m.uom_id.compare(m.quantity, m.product_uom_qty) != 0 for m in moves):
                        raise UserError('Native inventory completion did not satisfy full handover.')
                finally:
                    _HANDOVER.reset(token)
                credential._update({'state': 'consumed', 'consumed_at': now})
                self._op_write({'state': 'collected', 'collected_datetime': now,
                    'collected_by_id': self.env.uid, 'completed_picking_ids': [(6, 0, pickings.ids)], 'collection_verified': True})
                self._event('credential_consumed', 'ready', 'collected', reason=f'Credential version {credential.version}')
                self._event('collected', 'ready', 'collected', reason=f'Native operations {pickings.ids}')
                self.env['gt.pickup.notification']._obsolete(self, credential)
                self.env['gt.pickup.notification']._queue(self, 'collected', 'collection:completed')
        except PG_CONCURRENCY_EXCEPTIONS_TO_RETRY:
            raise
        except ConcurrencyError:
            raise
        except Exception:
            self.invalidate_recordset()
            credential.invalidate_recordset()
            self._event('native_handover_failed', 'ready', 'ready', reason='Native validation failed or requires additional input; no handover committed')
            self._set_issue('Collection blocked: review native inventory quantities, tracking, permissions and validation requirements.')
            return 'Native handover could not complete. Resolve inventory preparation and retry; no collection was recorded.'
        return False

    def action_collect(self):
        self._op_authorize()
        return {'type': 'ir.actions.act_window', 'res_model': 'gt.pickup.collect.wizard',
                'name': 'Collect order', 'view_mode': 'form', 'target': 'new',
                'context': {'default_booking_id': self.id}}

    def action_regenerate_code(self):
        self._op_authorize(manager=True)
        return {'type': 'ir.actions.act_window', 'res_model': 'gt.pickup.regenerate.wizard',
                'name': 'Replace collection code', 'view_mode': 'form', 'target': 'new',
                'context': {'default_booking_id': self.id}}


class CollectWizard(models.TransientModel):
    _name = 'gt.pickup.collect.wizard'
    _description = 'Secure customer collection'
    _transient_max_hours = 0.05

    booking_id = fields.Many2one('gt.pickup.booking', required=True)
    sale_order_id = fields.Many2one(related='booking_id.sale_order_id')
    partner_id = fields.Many2one(related='booking_id.partner_id')
    location_id = fields.Many2one(related='booking_id.location_id')
    local_pickup_time = fields.Char(related='booking_id.local_pickup_time')
    stock_readiness = fields.Selection(related='booking_id.stock_readiness')
    checklist_ids = fields.One2many(related='booking_id.checklist_ids')
    handover_picking_ids = fields.Many2many(related='booking_id.handover_picking_ids')
    # Nonstored field with inert inverse: plaintext never enters transient SQL rows.
    code = fields.Char(compute='_compute_code', inverse='_inverse_code', store=False)
    result_message = fields.Char(readonly=True)

    @api.model_create_multi
    def create(self, values_list):
        for values in values_list:
            authorize_wizard_values(self.env, values)
        return super().create(values_list)

    def write(self, values):
        self.check_access('write')
        if 'booking_id' in values or {'create_uid', 'create_date', 'write_uid', 'write_date'}.intersection(values):
            authorize_wizard_values(self.env, values)
        return super().write(values)

    def _compute_code(self):
        for wizard in self:
            wizard.code = False

    def _inverse_code(self):
        pass

    def action_verify_collect(self, submitted_code=None):
        self.ensure_one()
        self.check_access('write')
        code = submitted_code or ''
        self.code = False
        error = self.booking_id._collect(code)
        self.write({'result_message': error or 'Collection completed.'})
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': self.id,
                'view_mode': 'form', 'target': 'new'}


class RegenerateWizard(models.TransientModel):
    _name = 'gt.pickup.regenerate.wizard'
    _description = 'Authorized collection code replacement'

    booking_id = fields.Many2one('gt.pickup.booking', required=True)
    reason = fields.Selection([('not_received', 'Customer did not receive email'),
        ('expired', 'Collection code expired'), ('locked', 'Code locked after failed attempts'),
        ('compromised', 'Customer reports compromised code'),
        ('configuration', 'Notification configuration corrected')], required=True)
    result_message = fields.Char(readonly=True)

    @api.model_create_multi
    def create(self, values_list):
        for values in values_list:
            authorize_wizard_values(self.env, values, manager=True)
        return super().create(values_list)

    def write(self, values):
        self.check_access('write')
        if 'booking_id' in values or {'create_uid', 'create_date', 'write_uid', 'write_date'}.intersection(values):
            authorize_wizard_values(self.env, values, manager=True)
        return super().write(values)

    def action_apply(self):
        self.ensure_one()
        self.check_access('write')
        reason = dict(self._fields['reason'].selection).get(self.reason)
        error = self.booking_id._regenerate(reason)
        self.result_message = error or 'Replacement notification queued. The previous code is invalid.'
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': self.id,
                'view_mode': 'form', 'target': 'new'}
