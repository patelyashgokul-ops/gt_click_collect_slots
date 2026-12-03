"""Reusable native pickup fixtures for this and later development phases."""
from datetime import datetime
import os
import secrets
import logging
import psutil
from unittest.mock import patch

from odoo import fields
from odoo.tests import TransactionCase
from odoo.tests.common import new_test_user


class PickupBrowserMixin:
    """Tolerate an already-exited Windows Chrome only after actual JS success.

    Native browser startup, script failures, timeouts and all business assertions
    remain fatal. No Odoo/psutil source is changed and no browser check is skipped.
    """
    def browser_js(self, *args, **kwargs):
        from odoo.tests.common import ChromeBrowser
        run = ChromeBrowser._wait_code_ok
        succeeded = False

        def verify(browser, *values, **options):
            nonlocal succeeded
            result = run(browser, *values, **options)
            succeeded = (browser._result.done() and browser._result.exception() is None
                and browser._result.result() is True)
            return result

        with patch.object(ChromeBrowser, '_wait_code_ok', verify):
            try:
                return super().browser_js(*args, **kwargs)
            except psutil.NoSuchProcess:
                if not succeeded:
                    raise
                logging.getLogger(__name__).warning(
                    'Native Chromium exited during cleanup after verified JavaScript success; continuing business postconditions.')


def at_time(value):
    return patch('odoo.fields.Datetime.now', return_value=value)


def isolated_payment_provider(env, partner=None):
    """Dummy provider with a real native bank journal, never a remote gateway."""
    provider = env['payment.provider'].create({'name': 'Isolated pickup provider', 'code': 'none', 'is_live': False})
    journal = env['account.journal'].create({'name': 'Isolated pickup bank', 'code': f'G{provider.id:04X}', 'type': 'bank', 'company_id': env.company.id})
    def account(suffix, name, account_type):
        return env['account.account'].create({'name': name, 'code': f'GT{provider.id}{suffix}',
            'account_type': account_type, 'reconcile': account_type != 'asset_cash',
            'company_ids': [(6, 0, env.company.ids)]})
    outstanding = account('O', 'Isolated outstanding receipts', 'asset_current')
    receivable = account('R', 'Isolated receivable', 'asset_receivable')
    journal.default_account_id = account('B', 'Isolated bank', 'asset_cash')
    journal.inbound_payment_method_line_ids[:1].write({'payment_provider_id': provider.id, 'payment_account_id': outstanding.id})
    if partner:
        partner.property_account_receivable_id = receivable
    provider.invalidate_recordset(['journal_id'])
    method = env['payment.method'].create({'name': 'Isolated pickup method', 'code': 'gt_test', 'provider_id': provider.id, 'active': True})
    return provider, method


class PickupFixtures:
    def __init__(self, env):
        self.env = env

    def company(self, name='Pickup second company'):
        return self.env['res.company'].create({'name': name})

    def warehouse(self, company=None, code='TCC', name='Pickup test warehouse'):
        company = company or self.env.company
        return self.env['stock.warehouse'].with_company(company).create({'name': name + ' ' + code, 'code': code, 'company_id': company.id})

    def location(self, warehouse, **values):
        return self.env['gt.pickup.location'].with_company(warehouse.company_id).create(dict({
            'name': 'Test pickup', 'warehouse_id': warehouse.id,
            'company_id': warehouse.company_id.id, 'preparation_minutes': 0,
            'horizon_days': 2, 'cutoff_minutes': 0,
        }, **values))

    def schedule(self, location, weekday=None, opening=0, closing=1440, **values):
        return self.env['gt.pickup.schedule'].with_company(location.company_id).create(dict({
            'location_id': location.id, 'weekday': str(fields.Datetime.now().weekday() if weekday is None else weekday),
            'opening_minute': opening, 'closing_minute': closing,
        }, **values))

    def website(self, company=None, name='Pickup test website'):
        company = company or self.env.company
        return self.env['website'].with_company(company).create({'name': name, 'company_id': company.id})

    def order(self, location, website=None):
        env = self.env['sale.order'].with_company(location.company_id).env
        product = env['product.product'].create({'name': 'Pickup service', 'type': 'service', 'company_id': location.company_id.id})
        carrier = env['delivery.carrier'].create({'name': 'Test pickup', 'delivery_type': 'in_store', 'product_id': product.id, 'company_id': location.company_id.id})
        carrier.warehouse_ids = location.warehouse_id
        partner = env['res.partner'].create({'name': 'Pickup customer', 'pickup_location_data': {'id': location.warehouse_id.id}, 'pickup_delivery_method_id': carrier.id})
        return env['sale.order'].create({'partner_id': partner.id, 'partner_shipping_id': partner.id, 'carrier_id': carrier.id, 'warehouse_id': location.warehouse_id.id, 'website_id': website.id if website else False})

    def closure(self, location, day, **values):
        return self.env['gt.pickup.closure'].with_company(location.company_id).create(dict({
            'location_id': location.id, 'date_from': day, 'date_to': day, 'reason': 'Test closure',
        }, **values))

    def user(self, login='pickup_restricted', manager=False, company=None, sales=False):
        company = company or self.env.company
        groups = 'base.group_user,gt_click_collect_slots.group_' + ('manager' if manager else 'operator')
        if sales:
            groups += ',sales_team.group_sale_salesman_all_leads'
        return new_test_user(self.env['res.users'].with_context(no_reset_password=True).env, login=login, groups=groups, company_id=company.id, company_ids=[(6, 0, [company.id])])


class PickupCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        key = patch.dict(os.environ, {'GT_PICKUP_OTP_SECRET': secrets.token_hex(32)})
        key.start()
        cls.addClassCleanup(key.stop)
        clock = at_time(datetime(2030, 1, 7, 8, 1))
        clock.start()
        cls.addClassCleanup(clock.stop)
        cls.factory = PickupFixtures(cls.env)
        cls.location = cls.factory.location(cls.factory.warehouse())
        cls.schedule = cls.factory.schedule(cls.location)

    def _order_and_slots(self):
        return self.factory.order(self.location), self.env['gt.pickup.slot']._generate(self.location)

    def _operator(self):
        return self.factory.user()
