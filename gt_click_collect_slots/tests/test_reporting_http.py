"""Real Chromium dashboard/native report smoke and direct RPC authorization."""
from unittest.mock import patch
from odoo.tests import HttpCase, tagged
from odoo.tests.common import ChromeBrowser
from .common import PickupFixtures, PickupBrowserMixin


@tagged('post_install', '-at_install')
class TestReportingHttp(PickupBrowserMixin, HttpCase):
    def browser_js(self, *args, **kwargs):
        run = ChromeBrowser._wait_code_ok
        def capture(browser, *values, **options):
            result = run(browser, *values, **options)
            browser.take_screenshot(prefix='phase05_').result(timeout=20)
            return result
        with patch.object(ChromeBrowser, '_wait_code_ok', capture):
            return super().browser_js(*args, **kwargs)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        f = PickupFixtures(cls.env)
        cls.manager = f.user(login='pickup_dashboard_browser', manager=True, sales=True)
        cls.location = f.location(f.warehouse(code='RUI'), manager_id=cls.manager.id)
        cls.manager.group_ids += cls.env.ref('base.group_allow_export')
        for day in range(7):
            f.schedule(cls.location, weekday=day)
        slots = cls.env['gt.pickup.slot']._generate(cls.location)
        cls.booking = cls.env['gt.pickup.booking']._hold(f.order(cls.location), slots[0])
        cls.booking._op_write({'state': 'booked', 'booked_datetime': slots[0].start_datetime})

    def test_t331_t332_t333_direct_http_rpc(self):
        self.authenticate(None, None)
        response = self.url_open('/web/dataset/call_kw/gt.pickup.dashboard/get_dashboard', json={
            'jsonrpc': '2.0', 'method': 'call', 'id': 1, 'params': {'model': 'gt.pickup.dashboard',
                'method': 'get_dashboard', 'args': [], 'kwargs': {'filters': {}}}})
        self.assertTrue(response.status_code != 200 or response.json().get('error'))
        self.authenticate(self.manager.login, 'unused')
        response = self.url_open('/web/dataset/call_kw/gt.pickup.dashboard/get_dashboard', json={
            'jsonrpc': '2.0', 'method': 'call', 'id': 1, 'params': {'model': 'gt.pickup.dashboard',
                'method': 'get_dashboard', 'args': [], 'kwargs': {'filters': {'location_id': self.location.id}}}})
        self.assertEqual(response.json()['result']['kpis']['total'], 1)
        response = self.url_open('/web/dataset/call_kw/gt.pickup.slot.report/init', json={
            'jsonrpc': '2.0', 'method': 'call', 'id': 2, 'params': {'model': 'gt.pickup.slot.report',
                'method': 'init', 'args': [], 'kwargs': {}}})
        self.assertTrue(response.json().get('error'))

    def test_t334_t335_t336_t337_t338_dashboard_browser(self):
        self.browser_js('/odoo/action-gt_click_collect_slots.action_dashboard', """
        (async () => {
            const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
            const wait = async (fn, description) => {
                for (let i=0;i<400;i++) { const value=fn(); if(value) return value; await sleep(100); }
                throw new Error('Missing '+description);
            };
            const root = await wait(() => document.querySelector('.gt-dashboard'), 'dashboard');
            await wait(() => root.querySelector('.gt-kpi-total strong'), 'KPI');
            if(root.querySelector('.gt-kpi-total strong').textContent.trim() !== '1') throw new Error('Wrong scheduled KPI');
            if(!root.querySelector('.gt-trends table') || !root.querySelector('.gt-slots table')) throw new Error('Missing charts');
            const select = root.querySelector('[name="period"]');
            select.value='tomorrow'; select.dispatchEvent(new Event('change', {bubbles:true}));
            await wait(() => !root.querySelector('[role="status"]') && root.querySelector('.gt-kpi-total strong').textContent.trim() === '0', 'empty response');
            if(!root.querySelector('.gt-empty')) throw new Error('Missing empty state');
            select.value='month'; select.dispatchEvent(new Event('change', {bubbles:true}));
            select.value='today'; select.dispatchEvent(new Event('change', {bubbles:true}));
            await wait(() => !root.querySelector('[role="status"]') && root.querySelector('.gt-kpi-total strong').textContent.trim() === '1', 'latest filter response');
            const loc=root.querySelector('[name="location_id"]');
            loc.value=String(LOCATION_ID); loc.dispatchEvent(new Event('change',{bubbles:true}));
            await wait(() => !root.querySelector('[role="status"]'), 'location filter');
            const refresh=root.querySelector('header button'); refresh.click();
            await wait(() => !refresh.disabled, 'refresh completion');
            if(!root.textContent.includes('Last refreshed')) throw new Error('Missing refresh stamp');
            // Invalid custom request exercises friendly error with preserved results.
            select.value='custom'; select.dispatchEvent(new Event('change',{bubbles:true}));
            const from=await wait(() => root.querySelector('[name="date_from"]'), 'custom dates');
            from.value='2030-01-08'; from.dispatchEvent(new Event('change',{bubbles:true}));
            const to=root.querySelector('[name="date_to"]'); to.value='2030-01-07'; to.dispatchEvent(new Event('change',{bubbles:true}));
            await wait(() => root.querySelector('[role="alert"]'), 'friendly error');
            if(!root.querySelector('.gt-kpi-total strong')) throw new Error('Last good data lost');
            select.value='today'; select.dispatchEvent(new Event('change',{bubbles:true}));
            await wait(() => !root.querySelector('[role="alert"]') && !root.querySelector('[role="status"]'), 'recovery');
            root.querySelector('.gt-kpi-total').click();
            await wait(() => document.querySelector('.o_list_view'), 'native KPI drilldown');
            console.log('test successful');
        })().catch(error => console.error(error));
        """.replace('LOCATION_ID', str(self.location.id)), login=self.manager.login, timeout=180)

    def test_t323_t324_t325_reports_browser(self):
        for action in ('booking_analysis', 'slot_analysis'):
            self.browser_js('/odoo/action-gt_click_collect_slots.'+action, """
            (async () => {
                const sleep=ms=>new Promise(r=>setTimeout(r,ms));
                const wait=async selector=>{for(let i=0;i<300;i++){const e=document.querySelector(selector);if(e)return e;await sleep(100);}throw new Error('Missing '+selector);};
                await wait('.o_list_view');
                (await wait('.o_switch_view.o_pivot')).click();
                await wait('.o_pivot');
                (await wait('.o_switch_view.o_graph')).click();
                await wait('.o_graph_view');
                // A view container can appear before the lazy chart library loads.
                // Require actual painted pixels before ending the browser session.
                let painted = false;
                for (let i = 0; i < 600; i++) {
                    const canvas = document.querySelector('.o_graph_view canvas');
                    if (canvas && canvas.width && canvas.height) {
                        const pixels = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data;
                        if (pixels.some((value, index) => index % 4 === 3 && value > 0)) {
                            painted = true;
                            break;
                        }
                    }
                    await sleep(100);
                }
                if (!painted) throw new Error('Native graph canvas did not render');
                console.log('test successful');
            })().catch(e=>console.error(e));
            """, login=self.manager.login, timeout=180)

    def test_t337_mobile_dashboard(self):
        self.browser_size = '390x844'
        self.browser_js('/odoo/action-gt_click_collect_slots.action_dashboard', """
        (async () => {
            for(let i=0;i<400;i++) {
                const root=document.querySelector('.gt-dashboard');
                if(root && root.querySelector('.gt-kpi-total strong')) {
                    if(root.scrollWidth > root.clientWidth+2) throw new Error('Dashboard overflows mobile width');
                    if(getComputedStyle(root.querySelector('.gt-grid')).gridTemplateColumns.split(' ').length !== 1) throw new Error('Mobile grid did not collapse');
                    console.log('test successful'); return;
                }
                await new Promise(r=>setTimeout(r,100));
            }
            throw new Error('Mobile dashboard did not load');
        })().catch(e=>console.error(e));
        """, login=self.manager.login, timeout=180)
