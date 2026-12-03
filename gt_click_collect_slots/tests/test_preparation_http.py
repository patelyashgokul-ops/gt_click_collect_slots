"""T163: native Odoo HttpCase with a real Chromium backend workflow."""
import os
import secrets
from unittest.mock import patch
from odoo.tests import HttpCase, tagged
from .common import PickupFixtures, PickupBrowserMixin
from .preparation_common import preparation_fixture


@tagged('post_install', '-at_install')
class TestPreparationUI(PickupBrowserMixin, HttpCase):
    def test_t163_backend_preparation(self):
        key = patch.dict(os.environ, {'GT_PICKUP_OTP_SECRET': secrets.token_hex(32)})
        key.start()
        self.addCleanup(key.stop)
        b, line, slots = preparation_fixture(self.env)
        user = PickupFixtures(self.env).user(login='gt_preparation_browser', sales=True)
        user.group_ids += self.env.ref('stock.group_stock_user')
        b.location_id.operator_ids = user
        code = """
        (async () => {
            const wait = async (selector) => {
                for (let i = 0; i < 600; i++) {
                    const element = document.querySelector(selector);
                    if (element && element.getClientRects().length) return element;
                    await new Promise(resolve => setTimeout(resolve, 100));
                }
                throw new Error('Missing preparation UI: ' + selector);
            };
            const click = async (name) => (await wait('button[name="'+name+'"]')).click();
            await click('action_claim');
            await wait('.o_field_widget[name="assigned_user_id"] a');
            await click('action_start_preparation');
            await wait('button[name="action_complete_checks"]');
            await click('action_complete_checks');
            await wait('.o_field_widget[name="preparation_completed_at"]');
            // Wait for the recorded timestamp; rendering the field alone is insufficient.
            for (let i = 0; i < 600; i++) {
                const field = document.querySelector('.o_field_widget[name="preparation_completed_at"]');
                if (field && field.textContent.trim()) break;
                await new Promise(resolve => setTimeout(resolve, 100));
            }
            await click('action_mark_ready');
            await wait('.o_statusbar_status button[data-value="ready"].o_arrow_button_current');
            if (!document.querySelector('button[name="action_collect"]')) throw new Error('Secure collection action missing');
            console.log('test successful');
        })().catch(error => console.error(error));
        """
        self.browser_js(f'/odoo/action-gt_click_collect_slots.action_preparation/{b.id}', code,
            login=user.login, timeout=180)
        b.invalidate_recordset()
        self.assertEqual(b.state, 'ready')
        self.assertNotEqual(line.move_ids.state, 'done')
