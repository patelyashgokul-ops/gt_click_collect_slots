"""Real native HTTP session, CSRF and portal-token authorization checks."""
from datetime import datetime
from odoo.tests import HttpCase, tagged
from odoo.tests.common import new_test_user
from .common import PickupFixtures, at_time


@tagged('post_install', '-at_install')
class TestCheckoutHttp(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        clock = at_time(datetime(2030, 1, 7, 8, 1))
        clock.start()
        cls.addClassCleanup(clock.stop)
        cls.factory = PickupFixtures(cls.env)
        cls.website = cls.env['website'].search([], limit=1)
        cls.website.write({'gt_slots_enabled': True, 'gt_reschedule_enabled': True})
        cls.location = cls.factory.location(cls.factory.warehouse(code='HTTP'), website_ids=[(6, 0, cls.website.ids)])
        cls.factory.schedule(cls.location)
        cls.order = cls.factory.order(cls.location, cls.website)
        cls.order.carrier_id.write({'is_published': True, 'website_id': cls.website.id})
        cls.order.partner_id.write({'street': '10 Test Street', 'city': 'Test City', 'zip': '94103',
            'country_id': cls.env.ref('base.us').id, 'email': 'http-test@example.invalid', 'phone': '+15555550100'})
        product = cls.env['product.product'].create({'name': 'HTTP pickup item', 'type': 'consu', 'list_price': 10})
        cls.env['sale.order.line'].create({'order_id': cls.order.id, 'product_id': product.id, 'product_uom_qty': 1})
        cls.slot = cls.env['gt.pickup.slot']._generate(cls.location)[3]
        cls.portal = new_test_user(cls.env, login='gt_phase2_portal', groups='base.group_portal', partner_id=cls.order.partner_id.id)
        cls.other = new_test_user(cls.env, login='gt_phase2_other', groups='base.group_portal')

    def login(self, user=None):
        self.authenticate(user.login if user else None, 'unused', session_extra={'sale_order_id': self.order.id})

    def post(self, path, **values):
        return self.url_open(path, data=dict(values, csrf_token=self.csrf_token()), timeout=60)

    def test_t57_authenticated(self):
        self.login(self.portal)
        response = self.post('/shop/pickup/reserve', slot=self.slot.id)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['selected'], self.slot.id)

    def test_t58_anonymous(self):
        self.login()
        response = self.post('/shop/pickup/slots')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['managed'])
        response = self.post('/shop/pickup/reserve', slot=self.slot.id)
        self.assertEqual(response.status_code, 200)

    def test_t60_no_cart_idor(self):
        self.authenticate(None, None)
        response = self.post('/shop/pickup/reserve', slot=self.slot.id, order_id=self.order.id)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(self.order._gt_bookings())

    def test_t65_direct_payment(self):
        self.login()
        token = self.order._portal_ensure_token()
        provider = self.env.ref('website_sale_collect.payment_provider_on_site')
        method = provider._get_pm_from_code('pay_on_site')
        response = self.url_open('/shop/payment/transaction/%s' % self.order.id, json={
            'jsonrpc': '2.0', 'method': 'call', 'params': {'access_token': token, 'provider_id': provider.id,
                'payment_method_id': method.id, 'token_id': None, 'flow': 'redirect', 'tokenization_requested': False,
                'landing_route': '/shop/payment/validate'}, 'id': 1,
        })
        data = response.json()
        self.assertTrue(data.get('error') or data.get('result', {}).get('state') == 'error')
        self.assertIn('pickup time', str(data))
        self.assertFalse(self.order.transaction_ids)

    def test_t82_unauthorized_reschedule(self):
        self.order._gt_select(self.slot.id)
        self.order.action_confirm()
        self.authenticate(self.other.login, 'unused')
        path = '/my/orders/%s/pickup' % self.order.id
        self.assertEqual(self.url_open(path).status_code, 404)
        self.assertEqual(self.post(path, slot=self.slot.id).status_code, 404)

    def test_portal_token(self):
        self.order._gt_select(self.slot.id)
        self.order.action_confirm()
        token = self.order._portal_ensure_token()
        self.authenticate(None, None)
        path = '/my/orders/%s/pickup' % self.order.id
        self.assertEqual(self.url_open(path, params={'access_token': token}, timeout=60).status_code, 200)
        self.assertEqual(self.url_open(path, params={'access_token': 'forged'}).status_code, 404)

    def test_t91_csrf_methods(self):
        self.login()
        response = self.url_open('/shop/pickup/reserve', data={'slot': self.slot.id})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.url_open('/shop/pickup/reserve').status_code, 405)
        self.assertFalse(self.order._gt_bookings())

    def test_valid_native_transaction_initiation(self):
        self.login()
        self.assertEqual(self.post('/shop/pickup/reserve', slot=self.slot.id).status_code, 200)
        self.assertEqual(self.url_open('/shop/payment', timeout=60).status_code, 200)
        provider = self.env.ref('website_sale_collect.payment_provider_on_site')
        method = provider._get_pm_from_code('pay_on_site')
        response = self.url_open('/shop/payment/transaction/%s' % self.order.id, json={
            'jsonrpc': '2.0', 'method': 'call', 'params': {
                'access_token': self.order._portal_ensure_token(), 'provider_id': provider.id,
                'payment_method_id': method.id, 'token_id': None, 'flow': 'redirect', 'tokenization_requested': False,
                'landing_route': '/shop/payment/validate'}, 'id': 1,
        }, timeout=60)
        data = response.json()
        self.assertFalse(data.get('error'), str(data.get('error', {}).get('message')))
        self.assertNotEqual(data.get('result', {}).get('state'), 'error', data.get('result', {}).get('state_message'))
        self.env.invalidate_all()
        self.assertEqual(len(self.order.transaction_ids), 1)
        self.assertEqual(self.order._gt_bookings().state, 'held')

    def test_t75_native_zero_checkout_route(self):
        self.order.order_line.product_id.list_price = 0
        self.order.carrier_id.product_id.list_price = 0
        self.order.carrier_id.fixed_price = 0
        self.order.order_line.price_unit = 0
        self.order._set_delivery_method(self.order.carrier_id)
        self.order._update_cart_taxes_and_prices()
        self.assertEqual(self.order.amount_total, 0)
        self.order._gt_select(self.slot.id)
        self.authenticate(None, None, session_extra={'sale_order_id': self.order.id, 'sale_last_order_id': self.order.id})
        response = self.url_open('/shop/payment/validate', timeout=60)
        self.assertEqual(response.status_code, 200)
        self.env.invalidate_all()
        self.assertEqual(self.order.state, 'sale')
        self.assertEqual(self.order._gt_bookings().state, 'booked')
        self.assertFalse(self.order.transaction_ids)
