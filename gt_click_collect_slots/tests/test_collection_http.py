"""Native order portal authorization and real browser collection input."""
import os
import secrets
from unittest.mock import patch
from urllib.parse import urlencode
from odoo.tests import HttpCase, tagged
from odoo.tests.common import new_test_user
from .common import PickupFixtures, PickupBrowserMixin
from .preparation_common import preparation_fixture


@tagged('post_install', '-at_install')
class TestCollectionHttp(PickupBrowserMixin, HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        key = patch.dict(os.environ, {'GT_PICKUP_OTP_SECRET': secrets.token_hex(32)})
        key.start()
        cls.addClassCleanup(key.stop)
        cls.factory = PickupFixtures(cls.env)
        cls.website = cls.env['website'].search([], limit=1)
        cls.website.write({'gt_slots_enabled': True, 'gt_reschedule_enabled': True})
        cls.booking, cls.line, cls.slots = preparation_fixture(cls.env, website=cls.website)
        cls.order = cls.booking.sale_order_id
        cls.order.partner_id.email = 'portal-collection@example.invalid'
        cls.order.company_id.email = 'pickup-store@example.invalid'
        cls.customer = new_test_user(cls.env['res.users'].with_context(no_reset_password=True).env, login='pickup_customer_a', groups='base.group_portal', partner_id=cls.order.partner_id.id)
        cls.other_booking, cls.other_line, _slots = preparation_fixture(cls.env, website=cls.website)
        cls.other = new_test_user(cls.env['res.users'].with_context(no_reset_password=True).env, login='pickup_customer_b', groups='base.group_portal', partner_id=cls.other_booking.partner_id.id)
        cls.other_booking.partner_id.email = 'portal-collection-b@example.invalid'
        cls.order.partner_id.email = 'portal-collection@example.invalid'
        cls.employee = cls.factory.user(login='pickup_collection_browser', sales=True)
        cls.employee.group_ids += cls.env.ref('stock.group_stock_user')
        cls.booking.location_id.operator_ids = cls.employee

    def make_ready(self):
        b = self.booking.with_user(self.employee)
        b.action_claim()
        b.action_start_preparation()
        b.action_complete_checks()
        with patch('odoo.addons.gt_click_collect_slots.models.collection.secrets.randbelow', return_value=4281):
            b.action_mark_ready()

    def test_t245_t246_t247_t249_native_portal(self):
        self.make_ready()
        path = '/my/orders/%s' % self.order.id
        self.authenticate(self.customer.login, 'unused')
        response = self.url_open(path)
        self.assertEqual(response.status_code, 200)
        self.assertIn('Ready for Collection', response.text)
        self.assertIn(self.booking.name, response.text)
        self.assertNotIn('004281', response.text)
        self.assertNotIn(self.booking._current_credential().digest, response.text)
        self.assertNotIn(self.other_booking.name, self.url_open('/my/orders/%s' % self.other_booking.sale_order_id.id).text)
        self.authenticate(self.other.login, 'unused')
        self.assertNotIn(self.booking.name, self.url_open(path).text)
        own_b = self.url_open('/my/orders/%s' % self.other_booking.sale_order_id.id)
        self.assertEqual(own_b.status_code, 200)
        self.assertIn(self.other_booking.name, own_b.text)
        self.authenticate(None, None)
        token = self.order._portal_ensure_token()
        self.assertEqual(self.url_open(path, params={'access_token': token}).status_code, 200)
        self.assertNotIn(self.booking.name, self.url_open(path, params={'access_token': 'forged'}).text)
        # Credential records never receive portal CRUD grants.
        self.assertFalse(self.env['gt.pickup.otp'].with_user(self.customer).has_access('read'))
        self.assertFalse(self.booking.with_user(self.employee)._collect('004281'))
        response = self.url_open(path, params={'access_token': token})
        self.assertEqual(response.status_code, 200)
        self.assertIn('Collected at (store local time)', response.text)
        self.assertIn(self.booking._customer_collected_time(), response.text)
        self.assertNotIn('004281', response.text)

    def test_collection_rpc_boundaries(self):
        self.make_ready()
        self.authenticate(self.employee.login, 'unused')
        response = self.url_open('/web/dataset/call_kw/gt.pickup.booking/_collect', json={
            'jsonrpc': '2.0', 'method': 'call', 'id': 1, 'params': {
                'model': 'gt.pickup.booking', 'method': '_collect', 'args': [[self.booking.id], '004281'], 'kwargs': {}}})
        self.assertTrue(response.json().get('error'))
        response = self.url_open('/web/dataset/call_kw/gt.pickup.otp/read', json={
            'jsonrpc': '2.0', 'method': 'call', 'id': 2, 'params': {
                'model': 'gt.pickup.otp', 'method': 'read',
                'args': [self.booking._current_credential().ids, ['digest']], 'kwargs': {}}})
        self.assertTrue(response.json().get('error'))

    def test_t248_cross_company_portal_reschedule(self):
        other_website = self.factory.website(company=self.factory.company('Portal other company'))
        other_website.domain = 'http://other-pickup.example.invalid'
        token = self.order._portal_ensure_token()
        self.authenticate(None, None)
        response = self.url_open('/my/orders/%s/pickup' % self.order.id,
            params={'access_token': token}, headers={'Host': 'other-pickup.example.invalid'})
        self.assertEqual(response.status_code, 404)
        self.assertNotIn(self.booking.name, response.text)

    def test_t250_backend_collection_browser(self):
        self.make_ready()
        code = """
        (async () => {
            const wait = async (selector) => {
                for (let i=0; i<600; i++) {
                    const element = document.querySelector(selector);
                    if (element && element.getClientRects().length) return element;
                    await new Promise(resolve => setTimeout(resolve, 100));
                }
                throw new Error('Missing collection interface: '+selector);
            };
            (await wait('button[name="action_collect"]')).click();
            const input = await wait('#gt-collection-code');
            if (input.type !== 'password' || input.inputMode !== 'numeric') throw new Error('Collection input privacy attributes missing');
            input.value = '999998'; input.dispatchEvent(new Event('input', {bubbles:true}));
            const wrongButton = await wait('.gt-collection-input button');
            for (let i=0; i<100 && wrongButton.disabled; i++) await new Promise(resolve => setTimeout(resolve,100));
            wrongButton.click();
            for (let i=0; i<400; i++) {
                const message = document.querySelector('.gt-collection-input [role="status"]');
                if (message && message.textContent.includes('not accepted')) break;
                if (i === 399) throw new Error('Wrong collection code was not rejected');
                await new Promise(resolve => setTimeout(resolve,100));
            }
            if ((await wait('#gt-collection-code')).value) throw new Error('Rejected input not cleared');
            const correctInput = await wait('#gt-collection-code');
            correctInput.value = '004281'; correctInput.dispatchEvent(new Event('input', {bubbles:true}));
            const button = await wait('.gt-collection-input button');
            for (let i=0; i<100 && button.disabled; i++) await new Promise(resolve => setTimeout(resolve,100));
            button.click();
            for (let i=0; i<600; i++) {
                const message = document.querySelector('.gt-collection-input [role="status"]');
                if (message && message.textContent.includes('Collection completed.')) {
                    if (input.value) throw new Error('Sensitive input not cleared');
                    const replay = await wait('#gt-collection-code');
                    replay.value = '004281'; replay.dispatchEvent(new Event('input', {bubbles:true}));
                    const retry = await wait('.gt-collection-input button');
                    for (let j=0; j<100 && retry.disabled; j++) await new Promise(resolve => setTimeout(resolve,100));
                    retry.click();
                    for (let j=0; j<400; j++) {
                        const result = document.querySelector('.gt-collection-input [role="status"]');
                        if (result && result.textContent.trim() && !result.textContent.includes('Collection completed.')) {
                            if ((await wait('#gt-collection-code')).value) throw new Error('Replay input not cleared');
                            console.log('test successful'); return;
                        }
                        await new Promise(resolve => setTimeout(resolve,100));
                    }
                    throw new Error('Duplicate collection was not rejected');
                }
                await new Promise(resolve => setTimeout(resolve,100));
            }
            throw new Error('Collection did not complete in the browser');
        })().catch(error => console.error(error));
        """
        self.browser_js(f'/odoo/action-gt_click_collect_slots.action_preparation/{self.booking.id}', code,
                        login=self.employee.login, timeout=180)
        self.booking.invalidate_recordset()
        self.assertEqual(self.booking.state, 'collected')
        self.assertEqual(self.line.move_ids.state, 'done')

    def test_t251_customer_portal_browser(self):
        self.make_ready()
        self.browser_js('/my/orders/%s' % self.order.id, """
            const section = document.querySelector('section[aria-label="Pickup booking"]');
            if (!section || !section.textContent.includes('Ready for Collection')) throw new Error('Pickup portal section missing');
            if (section.querySelector('input[type="password"]')) throw new Error('Portal must not expose collection entry');
            console.log('test successful');
        """, login=self.customer.login, timeout=120)

    def test_checkout_to_secure_collection(self):
        # A fresh draft cart follows the real zero-value native checkout route.
        f = self.factory
        order = f.order(self.booking.location_id, self.website)
        order.partner_id.write({'street': '10 Test Street', 'city': 'Test City', 'zip': '94103',
            'country_id': self.env.ref('base.us').id, 'email': 'checkout-pickup@example.invalid', 'phone': '+15555550100'})
        product = self.line.product_id
        from .preparation_common import receive
        receive(self.env, self.booking.warehouse_id, product, 1)
        line = self.env['sale.order.line'].create({'order_id': order.id, 'product_id': product.id,
            'product_uom_qty': 1, 'price_unit': 0})
        order.carrier_id.write({'is_published': True, 'website_id': self.website.id, 'fixed_price': 0})
        order.carrier_id.product_id.list_price = 0
        order._set_delivery_method(order.carrier_id)
        order.order_line.product_id.list_price = 0
        order.order_line.price_unit = 0
        order._update_cart_taxes_and_prices()
        self.assertEqual(order.amount_total, 0)
        self.authenticate(None, None, session_extra={'sale_order_id': order.id})
        response = self.url_open('/shop/pickup/reserve', data={'slot': self.slots[1].id, 'csrf_token': self.csrf_token()})
        self.assertEqual(response.status_code, 200)
        self.authenticate(None, None, session_extra={'sale_order_id': order.id, 'sale_last_order_id': order.id})
        self.assertEqual(self.url_open('/shop/payment/validate', timeout=60).status_code, 200)
        self.env.invalidate_all()
        b = order._gt_bookings().with_user(self.employee)
        self.assertEqual(b.state, 'booked')
        b.action_claim(); b.action_start_preparation(); b.action_complete_checks()
        with patch('odoo.addons.gt_click_collect_slots.models.collection.secrets.randbelow', return_value=9281):
            b.action_mark_ready()
        self.assertTrue(b._current_credential())
        self.assertFalse(b._collect('009281'))
        self.assertEqual(line.move_ids.state, 'done')
        self.assertEqual(b.state, 'collected')
        self.assertEqual(len(b.event_ids.filtered(lambda e: e.event_type == 'collected')), 1)
        dashboard = self.env['gt.pickup.dashboard'].with_user(self.employee)
        data = dashboard.get_dashboard({'location_id': b.location_id.id, 'period': 'custom',
            'date_from': str(b.pickup_date), 'date_to': str(b.pickup_date)})
        self.assertEqual(data['kpis']['collected'], 1)
        self.assertEqual(self.env['gt.pickup.booking'].with_user(self.employee)._read_group(
            [('id', '=', b.id)], [], ['collected_count:sum'])[0][0], 1)
