from odoo import fields, http
from odoo.http import request
from odoo.exceptions import AccessError, MissingError, ValidationError
from odoo.addons.portal.controllers.portal import CustomerPortal
from odoo.addons.sale.controllers.portal import PaymentPortal as SalePaymentPortal
from odoo.addons.website_sale_collect.controllers.payment import OnSitePaymentPortal


class PickupCheckout(CustomerPortal):
    def _cart(self):
        # Odoo 20 supplies request.cart through website's native session/login resolver.
        order = request.cart
        if (not order or order.website_id != request.env.website
                or order.company_id != request.env.website.company_id or order.state not in ('draft', 'sent')):
            raise AccessError(request.env._('Your checkout session has changed. Refresh your cart.'))
        return order.with_company(order.company_id)

    def _portal_order(self, order_id, access_token):
        if order_id == request.session.get('sale_last_order_id'):
            order = request.env['sale.order'].sudo().browse(order_id).exists()
            if not order:
                raise MissingError(request.env._('Order unavailable.'))
        else:
            order = self._document_check_access('sale.order', order_id, access_token)
        if order.website_id != request.env.website or order.company_id != request.env.website.company_id:
            raise AccessError(request.env._('This order is unavailable on this website.'))
        return order.with_company(order.company_id)

    def _payload(self, order, reschedule=False):
        if not order._gt_requires_slot():
            return {'managed': False}
        slots = order._gt_availability(reschedule=reschedule)
        location = order._gt_location()
        booking = order._gt_bookings().filtered(lambda b: b.state in ('held', 'booked'))[:1]
        return {'managed': True, 'slots': slots, 'store': location.warehouse_id.name,
                'address': location.warehouse_id.partner_id.contact_address,
                'timezone': location.timezone,
                'instructions': location.instructions if order.website_id.gt_show_instructions else '',
                'information': order.website_id.gt_booking_information or '',
                'selected': booking.slot_id.id if booking and (booking.state == 'booked' or booking.hold_expiry > fields.Datetime.now()) else False,
                'selected_label': booking.local_pickup_time if booking else '',
                'expires_in': max(0, int((booking.hold_expiry-fields.Datetime.now()).total_seconds())) if booking and booking.state == 'held' else None,
                'show_expiry': order.website_id.gt_show_expiry,
                'status': booking.state if booking else False}

    @http.route('/shop/pickup/slots', type='http', auth='public', website=True, methods=['POST'], csrf=True, sitemap=False)
    def slots(self, **post):
        try:
            return request.make_json_response(self._payload(self._cart()))
        except (AccessError, ValidationError, MissingError):
            return request.make_json_response({'error': request.env._('Pickup scheduling is unavailable. Refresh your cart or contact the store.')}, status=400)

    @http.route('/shop/pickup/reserve', type='http', auth='public', website=True, methods=['POST'], csrf=True, sitemap=False)
    def reserve(self, slot=None, **post):
        try:
            order = self._cart()
            with request.env.cr.savepoint():
                order._gt_select(int(slot))
            return request.make_json_response(self._payload(order))
        except (ValueError, TypeError, ValidationError):
            return request.make_json_response({'error': request.env._('This pickup time could not be reserved. Refresh availability and choose another time.')}, status=409)
        except (AccessError, MissingError):
            return request.make_json_response({'error': request.env._('Your checkout session is unavailable. Refresh your cart.')}, status=403)

    @http.route('/shop/pickup/extend', type='http', auth='public', website=True, methods=['POST'], csrf=True, sitemap=False)
    def extend(self, **post):
        try:
            order = self._cart()
            with request.env.cr.savepoint():
                order._gt_require_hold()
                order._gt_bookings().filtered(lambda b: b.state == 'held')._extend_hold()
            return request.make_json_response(self._payload(order))
        except (AccessError, MissingError, ValidationError):
            return request.make_json_response({'error': request.env._('This reservation cannot be extended. Choose an available pickup time.')}, status=409)

    @http.route('/my/orders/<int:order_id>/pickup', type='http', auth='public', website=True, methods=['GET', 'POST'], csrf=True, sitemap=False)
    def reschedule(self, order_id, access_token=None, slot=None, **post):
        try:
            order = self._portal_order(order_id, access_token)
        except (AccessError, MissingError):
            return request.not_found()
        error = None
        data = None
        if request.httprequest.method == 'POST':
            try:
                with request.env.cr.savepoint():
                    order._gt_select(int(slot), reschedule=True)
            except (ValueError, TypeError, ValidationError):
                error = request.env._('The pickup time could not be changed. Your existing booking is preserved.')
        try:
            data = self._payload(order, reschedule=True)
        except ValidationError:
            error = error or request.env._('This booking cannot be rescheduled online. Please contact the store.')
        return request.render('gt_click_collect_slots.reschedule', {
            'order': order, 'data': data, 'error': error, 'access_token': access_token or '',
        }, headers=[('Cache-Control', 'no-store'), ('Referrer-Policy', 'same-origin')])


class PickupPayment(OnSitePaymentPortal):
    def _validate_transaction_for_order(self, transaction, sale_order):
        super()._validate_transaction_for_order(transaction, sale_order)
        if sale_order.website_id != request.env.website or sale_order.company_id != request.env.website.company_id:
            raise ValidationError(request.env._('Checkout website has changed.'))
        sale_order.with_company(sale_order.company_id)._gt_require_hold()


class PickupPortalPayment(SalePaymentPortal):
    @http.route()
    def portal_order_transaction(self, order_id, access_token, **kwargs):
        order = self._document_check_access('sale.order', order_id, access_token)
        if order.state in ('draft', 'sent'):
            order.with_company(order.company_id)._gt_require_hold()
        return super().portal_order_transaction(order_id, access_token, **kwargs)
