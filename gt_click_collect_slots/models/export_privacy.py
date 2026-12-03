"""Keep native exports while rejecting secret paths through related business records."""
from odoo import models
from odoo.exceptions import AccessError


class PickupExportPrivacy(models.AbstractModel):
    _inherit = 'base'

    def export_data(self, fields_to_export):
        if self._name.startswith('gt.pickup.'):
            protected = {'access_token', 'signup_token', 'signup_url', 'digest', 'salt', 'key_version',
                'body', 'body_html', 'body_plain', 'password', 'smtp_pass', 'smtp_password',
                'api_key', 'api_secret', 'secret', 'verification_code', 'otp_code'}
            for path in fields_to_export:
                # Native export paths can include a language suffix, including
                # on related fields. Never inspect or return the secret value.
                parts = [part.split('@', 1)[0].lower() for part in path.replace('.', '/').split('/')]
                if any(part in protected or part.endswith('_token') for part in parts):
                    raise AccessError(self.env._(
                        'Security tokens, collection secrets and private email content cannot be exported from Click & Collect.'))
        return super().export_data(fields_to_export)
