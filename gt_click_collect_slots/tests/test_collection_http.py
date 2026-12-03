"""Native order portal authorization and real browser collection input."""
import os
import secrets
from unittest.mock import patch
from urllib.parse import urlencode
from odoo.tests import HttpCase, tagged
from odoo.tests.common import new_test_user
from .common import PickupFixtures
from .preparation_common import preparation_fixture


@tagged('post_install', '-at_install')
class TestCollectionHttp(HttpCase):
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
        cls.customer = new_test_user(cls.env, login='pickup_customer_a', groups='base.group_portal', partner_id=cls.order.partner_id.id)
        cls.other = new_test_user(cls.env, login='pickup_customer_b', groups='base.group_portal')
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
        self.authenticate(self.other.login, 'unused')
        self.assertNotIn(self.booking.name, self.url_open(path).text)
        self.authenticate(None, None)
        token = self.order._portal_ensure_token()
        self.assertEqual(self.url_open(path, params={'access_token': token}).status_code, 200)
        self.assertNotIn(self.booking.name, self.url_open(path, params={'access_token': 'forged'}).text)
        # Credential records never receive portal CRUD grants.
        self.assertFalse(self.env['gt.pickup.otp'].with_user(self.customer).has_access('read'))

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
            input.value = '004281'; input.dispatchEvent(new Event('input', {bubbles:true}));
            const button = await wait('.gt-collection-input button');
            for (let i=0; i<100 && button.disabled; i++) await new Promise(resolve => setTimeout(resolve,100));
            button.click();
            for (let i=0; i<600; i++) {
                const message = document.querySelector('.gt-collection-input [role="status"]');
                if (message && message.textContent.includes('Collection completed.')) {
                    if (input.value) throw new Error('Sensitive input not cleared');
                    console.log('test successful'); return;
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
