from odoo import http, fields
from odoo.http import request, route
import base64
import json

import sys, os, traceback

from datetime import datetime

from ..jwt.login import token_required
from ..jwt.login import log_request

model_map = dict([
    ('invoice', 'account.move'),
    ('invoiceline', 'account.move.line'),
])

import logging
_logger = logging.getLogger(__name__)

def modify_binary(model, result):
    for res in result:
        for key in res:
            if isinstance(model._fields[key], fields.Binary) and res[key]:
                res[key] = base64.b64encode(res[key]).decode()
    return result


class ApiModel(http.Controller):

    @route(route=['/api/v1/get/<req_model>',
                  '/api/v1/get/<req_model>/<int:record_id>'],
           methods=['GET'], type='json', auth='public', csrf=False)
    @token_required
    @log_request
    def get_data(self, req_model, record_id=False, debug=False, **kwargs):
        model = request.env[model_map[req_model]]
        arguments = request.httprequest.args
        limit = arguments.get('limit')
        offset = arguments.get('offset', 0)
        order = arguments.get('order')
        if limit:
            limit = int(limit)
        if offset:
            offset = int(offset)

        field_list = model._api_get_fields(req_model)
        offset, limit, order = model._api_search_param(req_model) if hasattr(
            model, '_api_search_param') else (offset, limit, order)
        search_domain = model._api_search_domain(req_model) if hasattr(
            model, '_api_search_domain') else []
        if record_id:
            search_domain.append(('id', '=', record_id))
        result = model.search_read(
            search_domain, field_list, offset,
            limit, order)
        modified_binary_result = modify_binary(model, result)
        modified_result = model._api_modify_result(modified_binary_result, req_model) if hasattr(
            model, '_api_modify_result') else result
        return {
            'result': {
                'count': len(modified_result),
                'datas': modified_result,
            }
        }

    @route(route=['/api/v1/post/invoice'],
           methods=['POST'], type='json', auth='public', csrf=False)
    @token_required
    @log_request
    def post_invoice(self, **kwargs):
        body = request.jsonrequest
        result = request.env['account.move'].sudo(
        ).api_post_invoice(body, **kwargs)
        return {'result': result, 'code': 201}

    @route(route=['/api/v1/post/delivery-order'],
           methods=['POST'], type='json', auth='public', csrf=False)
    @token_required
    @log_request
    def post_delivery_order(self, **kwargs):
        """currenctly this method is deactivated untill advance receipt is implemented on production"""
        body = request.jsonrequest
        print ('body request /api/v1/post/delivery-order : ', body)
        return {}
        try:
            body = request.jsonrequest
            print ('body request /api/v1/post/delivery-order : ', body)
            
            result = request.env['stock.picking'].api_post_delivery_order(body, **kwargs)
            
            print ('response /api/v1/post/delivery-order : ', result)
            return {'result': result, 'code': 201}

        except Exception as err:
            now = datetime.today().isoformat()
            exc_type, exc_obj, exc_tb = sys.exc_info()
            tb = traceback.extract_tb(exc_tb)[-1]
            # print('11111111111111111 errrror',exc_type, tb[2], tb[1], err)
            _logger.info("technical errrrrrrrrrrrror")
            _logger.info(err)
            fname = os.path.split(exc_tb.tb_frame.f_code.co_filename)[1]
            _logger.info(exc_type, fname, exc_tb.tb_lineno)
            # self.save_log(now, exc_type, tb[2], tb[1], err)
            return {'result': "Technical Error1", 'code': 201}
    
    def prepare_partner(self, data):
        partner = {}
        partner['name'] = data.get('customer_name')        
        partner['phone'] = data.get('no_telp')
        partner['email'] = data.get('email')
        partner['company_type'] = 'company'
        partner['ref'] = data.get('customer_code_ref')
        partner['customer_rank'] = True
        
        return partner
    
    @staticmethod
    def validation_body_clinic(body):
        data = body.get("data")
        product_discount = 671
        order_line = data.get('order_line')
        if not data.get("date_order"):
            return "Empty date_order"
        if not data.get("customer_name"):
            return "Empty customer_name"
        if not data.get("customer_code_ref"):
            return "Empty customer_code_ref"
        if not data.get("x_studio_agsi_order_id"):
            return "Empty x_studio_agsi_order_id"
        # if not data.get("order_type") or data.get("order_type") != 'CLINIC':
        #     return "order type must be clinic"
        if not data.get("x_studio_reconcile_model"):
            return "Empty x_studio_reconcile_model"
        if not data.get("pricelist_id"):
            return "Empty pricelist"
        so_obj = request.env['sale.order'].search(
            [('x_studio_agsi_order_id', '=', data.get('x_studio_agsi_order_id')), ('state', '!=' , 'cancel')], limit=1)
        
        if so_obj:
            return "Order ID already exists in Sales Order %s" % so_obj.name
            
        
        for line in order_line:
            if line[2].get("product_id") == product_discount:
                continue

            if not line[2].get("default_code"):
                return "Empty default_code"
            if not line[2].get("product_name"):
                return "Empty product_name"
            if not line[2].get("product_uom_qty"):
                return "Empty product_uom_qty"
            if not line[2].get("price_unit"):
                return "Empty price_unit"
            if not line[2].get("patient_name"):
                return "Empty patient_name"
            if not line[2].get("customer_code_ref"):
                return "Empty customer_code_ref"
            if not line[2].get("sample_date"):
                return "Empty sample_date"
    
    @route(route=['/api/v1/post/webclinic'],
           methods=['POST'], type='json', auth='public', csrf=False)
    @token_required
    @log_request
    def post_sale_order_webclinic(self, **kwargs):
        """
            1. Setiap quotation yg dikirim dari web clinic, yg sudah bayar akan otomatis create invoice. flagnya : payment_status(paid, not_paid)
        """

        try:
            body = request.jsonrequest
            validation = ApiModel.validation_body_clinic(body)

            if validation:
                return {"code": 201, "result": {"status": "fail", "description": validation}}

            data = body.get('data')
            ref = data.get('customer_code_ref')

            
            request.env.cr.execute("BEGIN;")
            request.env.cr.execute("LOCK TABLE res_partner IN EXCLUSIVE MODE")

            
            partner = request.env['res.partner'].search([('ref', '=', ref)])

            if not partner:
                partner_data = self.prepare_partner(data)
                create_cust = request.env['res.partner'].create(partner_data)
                data['partner_id'] = create_cust.id
            else:
                data['partner_id'] = partner.id

            # Lanjut proses ke sale order
            result = request.env['sale.order'].api_post_web_clinic_multiple_cust_and_product(body)

            return {'result': result, 'code': 201}

        except Exception as e:
            request.env.cr.rollback()
            _logger.error(f"Error in post_sale_order_webclinic: {str(e)}")
            _logger.error(body)
            return {"code": 500, "result": {"status": "fail", "description": str(e)}}

    
    @route(route=['/api/v1/post/sotc'],
           methods=['POST'], type='json', auth='public', csrf=False)
    @token_required
    @log_request
    def post_sale_order_sotc(self, **kwargs):
        request_counter = 0
        body = request.jsonrequest
        print ('body request /api/v1/post/sotc : ', body)
        body_to_api_queue = json.dumps(body)
        # self.save_log_request_and_response(body)
        request.env['api.queue'].create({
            'payload': body_to_api_queue,
            'order_id': body.get('data')['x_studio_agsi_order_id'],
            'transaction_status': False
        })
        
        try:
            
            validation_errors = []
            queue_ = request.env['api.queue'].search([('transaction_status', '=', False)], order='id asc', limit=1)

            if queue_:
                for queue in queue_:
                    body_ = json.loads(queue.payload)
                    customer_name = body['data']['customer_name']
                    
                    if 'customer_code_ref' not in body['data']:                    
                        validation_errors.append({
                        "attribute": 'customer_code_ref',
                        "error": 'customer_code_ref is Required (not defined correctly in Request Body)'
                        })
                        return {'result': validation_errors, 'code': 201}
                    
                    if validation_errors:
                        return {'result': validation_errors, 'code': 201}
                    
                    customer_code_ref = body['data']['customer_code_ref']
                    partner = False
                    if customer_code_ref:
                        partner = request.env['res.partner'].search([('ref', '=', customer_code_ref)])
                    
                    if not partner:
                        partner = request.env['res.partner'].search([('name', '=', customer_name)])
                        
                    if partner:
                        result = request.env['sale.order'].api_post_sotc_with_available_cust(body_, **kwargs)
                        if result:
                            request.env.cr.execute(f"delete from api_queue")
                            request.env.cr.commit()
                            return {'result': result, 'code': 201}
                    else:
                        create_cust = request.env['res.partner'].create({
                            'name': customer_name,
                            'company_type': 'company',
                            'ref' : customer_code_ref
                        })
                        result = request.env['sale.order'].api_post_sotc(create_cust, body_, **kwargs)
                        if result:
                            request.env.cr.execute(f"delete from api_queue")
                            request.env.cr.commit()
                            return {'result': result, 'code': 201}
        except Exception as err:
            request.env.cr.execute(f"delete from api_queue")
            request.env.cr.commit()
            _logger.info("testttttttttttttttttttttttttttttt errr")
            _logger.info(str(err))

    @route(route=['/api/v1/post/sotd'],
           methods=['POST'], type='json', auth='public', csrf=False)
    @token_required
    @log_request
    def post_sale_order_sotd(self, **kwargs):
        try:
            request_counter = 0
            body = request.jsonrequest                   
            body_to_api_queue = json.dumps(body)
            request.env['api.queue'].create({
                'payload': body_to_api_queue,
                'order_id': body.get('data')['x_studio_agsi_order_id'],
                'transaction_status': False
            })

            queue_ = request.env['api.queue'].search([('transaction_status', '=', False)], order='id asc', limit=1)

            if queue_:
                for queue in queue_:
                    body_ = json.loads(queue.payload)
                    customer_name = body['data']['customer_name']
                    partner = request.env['res.partner'].search([('name', '=', customer_name)])
                    if partner:
                        result = request.env['sale.order'].api_post_sotd_with_available_cust(body_, **kwargs)
                        if result:
                            request.env.cr.execute(f"delete from api_queue")
                            request.env.cr.commit()
                            return {'result': result, 'code': 201}
                    else:
                        create_cust = request.env['res.partner'].create({
                            'name': customer_name,
                            'company_type': 'company'
                        })
                        result = request.env['sale.order'].api_post_sotd(create_cust, body_, **kwargs)
                        if result:
                            request.env.cr.execute(f"delete from api_queue")
                            request.env.cr.commit()
                            return {'result': result, 'code': 201}
        except Exception as err:
            now = datetime.today().isoformat()
            exc_type, exc_obj, exc_tb = sys.exc_info()
            tb = traceback.extract_tb(exc_tb)[-1]
            print(exc_type, tb[2], tb[1])
            # self.save_log(now, exc_type, tb[2], tb[1], err)
            print(traceback.format_exc())
            return {}
        

    def save_log_request_and_response(self, body, order_id=''):
        now = datetime.today().isoformat()
        with open("/home/odooadm/backup/odooLog/logRequestResponseOdoo.txt", mode="a+") as file:
            file.write(str(now) + str(order_id) + str(body) + "\n")


    def save_log(self, error_time='', ext_type='', param_one='', param_two='', description=''):
        with open("logServerOdoo.txt", mode="a+") as file:
            file.write(str(error_time) + str(ext_type) + str(param_one) + str(param_two) + str(description))

    @route(route=['/api/v1/post/sale-order'],
           methods=['POST'], type='json', auth='public', csrf=False)
    @token_required
    @log_request
    def post_sale_order(self, **kwargs):        
        request_counter = 0
        body = request.jsonrequest          
        print ('/api/v1/post/sale-order : ', body)
        body_to_api_queue = json.dumps(body)
        request.env['api.queue'].create({
            'payload': body_to_api_queue,
            'order_id': body.get('data').get('x_studio_agsi_order_id'),
            'transaction_status': False
        })
        queue_ = request.env['api.queue'].search([('transaction_status','=',False)], order='id asc', limit=1)
        check_queue = queue_ and queue_[0]

        if queue_:
            for queue in queue_:
                body_ = json.loads(queue.payload)
                customer_name = body['data']['customer_name']
                partner = request.env['res.partner'].search([('name', '=', customer_name)])
                if partner:                    
                    result = request.env['sale.order'].api_post_sale_order_with_available_cust(body_, **kwargs)
                    
                    if result:
                        request.env.cr.execute(f"delete from api_queue")
                        request.env.cr.commit()
                        return {'result': result, 'code': 201}
                else:
                    
                    create_cust = request.env['res.partner'].create({
                        'name': customer_name,
                        'company_type': 'company',
                        'property_product_pricelist': 15,
                    })
                    result = request.env['sale.order'].api_post_sale_order(create_cust, body_, **kwargs)
                    if result:
                        request.env.cr.execute(f"delete from api_queue")
                        request.env.cr.commit()
                        return {'result': result, 'code': 201}
    

    @route(route=['/api/v1/post/fix_data'],
           methods=['POST'], type='json', auth='public', csrf=False)
    @token_required
    @log_request
    def fix_data_entries(self, **kwargs):
        body = request.jsonrequest
        invoice_ids = body.get('invoice_ids')  # Expects list, e.g. [1, 2, 3]
        partner_id = body.get('partner_id')    # Expects integer

        _logger.info("invoice_ids: %s", invoice_ids)
        _logger.info("partner_id: %s", partner_id)

        if not invoice_ids or not partner_id:
            return {"error": "Missing 'invoice_ids' or 'partner_id'"}

        try:
            with request.env.cr.savepoint():
                query = '''
                    UPDATE account_move_line
                    SET partner_id = %s
                    WHERE move_id IN %s
                '''
                request.env.cr.execute(query, (partner_id, tuple(invoice_ids)))

            _logger.warning("Partner ID diubah menjadi %s untuk move_id: %s", partner_id, invoice_ids)
            return {"status": "success", "partner_id": partner_id, "invoice_ids": invoice_ids}

        except Exception as e:
            _logger.error("Gagal update partner_id: %s", str(e))
            return {"error": str(e)}
        
    @route(route=['/api/v1/post/fix_data_with_wrong_match'],
           methods=['POST'], type='json', auth='public', csrf=False)
    @token_required
    @log_request
    def fix_data_entries_with_wrong_match(self, **kwargs):
        body = request.jsonrequest
        move_id = body.get('move_id')
        move_line_id = body.get('move_line_id')
        _logger.info("move dan move line iddddddddddddddddd")
        _logger.info(move_id)
        _logger.info(move_line_id)
        try:
            with request.env.cr.savepoint():
                query = '''
                            UPDATE account_move_line SET move_id = %s where id = %s
                        '''
                request.env.cr.execute(query, (move_id, move_line_id))
                
                _logger.warning("move_id diubah menjadi %s untuk di move_line_id: %s", move_id, move_line_id)
                
        except Exception as e:
            _logger.error("Gagal update move line : %s", str(e))
            return {"error": str(e)}
        
        
    @route(route=['/api/v1/post/fix_data_partial_payment'],
           methods=['POST'], type='json', auth='public', csrf=False)
    @token_required
    @log_request
    def fix_data_entries_partial_payment(self, **kwargs):
        try:
            with request.env.cr.savepoint():
                query = '''
                            
                            UPDATE account_partial_reconcile SET amount = 0, debit_amount_currency = 0, credit_amount_currency = 0 
                            where credit_move_id = 2428039 and id = 218075
                        '''
                request.env.cr.execute(query)
                
                query_second = '''
                    UPDATE account_move SET amount_residual = 6414000, payment_state = 'not_paid' where id = 922107
                '''
                
                request.env.cr.execute(query_second)
                
                query_third = '''
                UPDATE account_move_line set amount_residual_currency = 6414000, amount_residual = 6414000 where id = 2424808 '''
                
                request.env.cr.execute(query_third)
                

                
                _logger.warning("membenarkan invoice yg partial payment. invoice id = 922107")
                
        except Exception as e:
            # _logger.error("Gagal update move line : %s", str(e))
            return {"error": str(e)}
        
    
    @route(route=['/api/v1/post/update_invoice_date'],
           methods=['POST'], type='json', auth='public', csrf=False)
    @token_required
    @log_request
    def update_invoice_date(self, **kwargs):
        
        try:
            # print()
            today = fields.Date.today()
            
            with request.env.cr.savepoint():
                query = '''
                    UPDATE account_move
                    SET date = %s
                    WHERE id = 942340
                '''
                request.env.cr.execute(query, [today])
                
                _logger.warning("membenarkan invoice yg partial payment. invoice id = 942340")
            
            return {}
                
            
                
        except Exception as e:
            # _logger.error("Gagal update move line : %s", str(e))
            return {"error": str(e)}

    def portal_api_validation(self, body):
        
        po_number = body.get('po_number')
        attachment_link = body.get('attachment_link')
        validation_errors = []        

        if not po_number:
            validation_errors.append({
                    "attribute": 'po_number',
                    "error": 'PO Number is Required (not defined correctly in Request Body)'
                })
            return {'code' : 401, 'result' : validation_errors}
            
        if not attachment_link:
            validation_errors.append({
                    "attribute": 'attachment_link',
                    "error": 'Attachment is Required (not defined correctly in Request Body)'
                })
            return {'code' : 401, 'result' : validation_errors}


    
    def validate_update_request_cro(self, body):
        Order = request.env['sale.order'].sudo()
        OrderLine = request.env['sale.order.line'].sudo()
        ProductTmpl = request.env['product.template'].sudo()
        Product = request.env['product.product'].sudo()
        admission_id = body.get('admission_id')
        if not admission_id:
            return {'error': 'admission_id is required'}

        order = Order.search([('x_studio_agsi_order_id', '=', admission_id),('state', '!=', 'cancel')], limit=1)
        if not order:
            return {'error': f'Order with admission_id {admission_id} not found'}

        kode_pemeriksaan = body.get('kode_pemeriksaan')
        if not kode_pemeriksaan:
            return {'error': 'kode_pemeriksaan is required'}

        product_tmpl = ProductTmpl.search([('default_code', '=', kode_pemeriksaan)], limit=1)
        if not product_tmpl:
            return {'error': f'Product template with default_code={kode_pemeriksaan} not found'}

        product = Product.search([('product_tmpl_id', '=', product_tmpl.id)], limit=1)
        if not product:
            return {'error': f'No product variant found for template id {product_tmpl.id}'}

        order = Order.search([('x_studio_agsi_order_id', '=', admission_id),('state', '!=', 'cancel')], limit=1)
        invoice = order.invoice_ids
        if invoice:
            return {"result": "error", "diagnostics" : "the order has been invoiced"}

        if len(order.order_line) > 1:
            return {"result": {"error" : "item more than one"}}

    
    @route(route=['/api/v1/post/ganti_pemeriksaan'],
       methods=['POST'], type='json', auth='public', csrf=False)
    @token_required
    @log_request
    def update_ganti_pemeriksaan(self, **kwargs):
        """This api is used to update order line. order line must be only one. this will remove the existing line and add new line with
        product provided in the api request
        
            {
                "admission_id" : "ANS-260-516-1121",
                "kode_pemeriksaan" : "PA023B",
                "price_unit" : 245000,
                "qty" : 1

            }
        """

        body = request.jsonrequest or {}

        Order, OrderLine, ProductTmpl, Product, StockPicking, StockMove, PickingType = self.instatiate_object()

        admission_id = body.get('admission_id')
        kode_pemeriksaan = body.get('kode_pemeriksaan')

        product_tmpl = ProductTmpl.search([('default_code', '=', kode_pemeriksaan)], limit=1)
        product = Product.search([('product_tmpl_id', '=', product_tmpl.id)], limit=1)
        order = Order.search([('x_studio_agsi_order_id', '=', admission_id),('state', '!=', 'cancel')], limit=1)

        qty = float(body.get('qty') or 1.0)
        price_unit = float(body.get('price_unit')) if body.get('price_unit') is not None else False

        diagnostics = {
            'order_id': order.id,
            'order_name': order.name,
            'product_id': product.id,
            'product_name': product.display_name,
        }
        
        try:
            if order.state not in ('draft', 'sent'):  # if already confirmed/sale
                # prefer using action_cancel only if needed; if custom flows exist, this might be adjusted
                try:
                    order.action_cancel()
                    # some workflows re-create as draft — we set it back to draft to allow line creation
                    order.write({'state': 'draft'})
                    
                except Exception:
                    # fallback: try direct write but log it
                    order.write({'state': 'draft'})
                    
        except Exception as e:
            _logger.exception("Failed to reset order state: %s", e)
        
        patient_name = ''
        booking_id = ''
        for line in order.order_line:
            patient_name = line.patient_name
            booking_id = line.booking_id
            line.unlink()

        try:
            new_line = OrderLine.new({
                'order_id': order.id,
                'product_id': product.id,
                'booking_id' : booking_id,
                'patient_name' : patient_name
            })
            
            try:
                # prefer the specific method name you have                
                new_line.product_id_change()
            except Exception:
                # fallback to generic onchange
                try:
                    new_line._onchange_product_id_set_values()
                except Exception:
                    _logger.debug("No specific product onchange found, relying on manual defaults")

            
            # ensure required values are present (override with body values)
            if not new_line.product_uom:
                new_line.product_uom = product.uom_id
            new_line.product_uom_qty = qty
            if price_unit:
                new_line.price_unit = price_unit

            # convert virtual record to create vals
            create_vals = new_line._convert_to_write(new_line._cache)

            # Create the real sale.order.line
            created_line = OrderLine.create(create_vals)
            
        except Exception as e:
            _logger.exception("Failed to create order line correctly: %s", e)
            
            return {"result": "Error When creating order line"}

        try:
            order.action_confirm()
        except Exception as e:
            _logger.exception("Failed to confirm order: %s", e)
            

        # 5) Collect picking info
        order._cr.commit() if hasattr(order, '_cr') else None  # commit so pickings are visible in some contexts
        pickings = order.picking_ids.sorted(key='id')
        
        # Refresh pickings after possible forced creation
        order.invalidate_cache()
        pickings = order.picking_ids.sorted(key='id')

        self.confirm_picking(order)

        return {"result": order.name}   

    
    def confirm_picking(self, order):
        for picking in order.picking_ids:
            if picking.state == 'assigned':
                for move in picking.move_ids_without_package:
                    for move_line in move.move_line_ids:
                        move_line.qty_done = move.product_uom_qty
                picking.button_validate()


    @route(route=['/api/v1/post/update-order'],
       methods=['POST'], type='json', auth='public', csrf=False)
    @token_required
    @log_request
    def update_bulk_quotation(self, **kwargs):
        """This api is used to add product in order line, without remove any line
            {
            "admission_id" : "ANS-260-516-1121",
            "kode_pemeriksaan" : "PA023B",
            "price_unit" : 245000,
            "qty" : 1

        }
        """
        body = request.jsonrequest or {}

        Order, OrderLine, ProductTmpl, Product, StockPicking, StockMove, PickingType = self.instatiate_object()
        
        admission_id = body.get('admission_id')
        if not admission_id:
            return {'error': 'admission_id is required'}

        order = Order.search([('x_studio_agsi_order_id', '=', admission_id),('state', '!=', 'cancel')], limit=1)
        if not order:
            return {'result': f'Order with admission_id {admission_id} not found'}

        kode_pemeriksaan = body.get('kode_pemeriksaan')
        if not kode_pemeriksaan:
            return {"result": 'kode_pemeriksaan is required'}
        
        product_tmpl = ProductTmpl.search([('default_code', '=', kode_pemeriksaan)], limit=1)
        if not product_tmpl:
            return {'result': f'Product template with default_code={kode_pemeriksaan} not found'}


        product = Product.search([('product_tmpl_id', '=', product_tmpl.id)], limit=1)
        if not product:
            return {'result': f'No product variant found for template id {product_tmpl.id}'}
        
        exist = False
        patient_name = ''
        booking_id = ''
        for so in order.order_line:
            patient_name = so.patient_name
            booking_id = so.booking_id
            if product.id == so.product_id.id:
                exist = True
                break
        if exist:
            return {"result": "exists", "diagnostics": {"exists"}}

        # qty and price
        qty = float(body.get('qty') or 1.0)
        price_unit = float(body.get('price_unit')) if body.get('price_unit') is not None else False
        force_create_picking = bool(body.get('force_create_picking', False))

        diagnostics = {
            'order_id': order.id,
            'order_name': order.name,
            'product_id': product.id,
            'product_name': product.display_name,
        }

        # 1) Cancel any draft invoices that might block confirmations (safe)
        
        try:
            draft_invs = order.invoice_ids.filtered(lambda i: i.state == 'draft')
            if draft_invs:
                diagnostics['cancel_invoices'] = [inv.number or inv.id for inv in draft_invs]
                # Use button_cancel in many versions — wrap in try
                try:
                    draft_invs.button_cancel()
                except Exception as e:
                    _logger.exception("Failed to button_cancel invoices: %s", e)
                    diagnostics['cancel_invoices_error'] = str(e)
        except Exception as e:
            _logger.exception("Invoice cancel check failed: %s", e)
            diagnostics['invoice_check_error'] = str(e)

        # 2) Ensure order is draft so we can safely add lines (try to avoid direct state write)
        
        try:
            if order.state not in ('draft', 'sent'):  # if already confirmed/sale
                # prefer using action_cancel only if needed; if custom flows exist, this might be adjusted
                try:
                    order.action_cancel()
                    # some workflows re-create as draft — we set it back to draft to allow line creation
                    order.write({'state': 'draft'})
                    diagnostics['order_state_after_reset'] = order.state
                except Exception:
                    # fallback: try direct write but log it
                    order.write({'state': 'draft'})
                    diagnostics['order_state_write'] = order.state
        except Exception as e:
            _logger.exception("Failed to reset order state: %s", e)
            diagnostics['order_reset_error'] = str(e)

        # 3) Build a new virtual order line and run onchange to fill fields like UoM, price, taxes, name
        
        try:
            new_line = OrderLine.new({
                'order_id': order.id,
                'product_id': product.id,
                'booking_id' : booking_id,
                'patient_name' : patient_name
            })

            # Run the same onchange as the UI to populate product_uom, product_uom_qty, taxes, name, price
            # Many modules implement product_id_change or _onchange_product_id_set_values - adapt if needed.
            # We'll try both common patterns to be robust:
            try:
                # prefer the specific method name you have
                new_line.product_id_change()
            except Exception:
                # fallback to generic onchange
                try:
                    new_line._onchange_product_id_set_values()
                except Exception:
                    _logger.debug("No specific product onchange found, relying on manual defaults")

            # ensure required values are present (override with body values)
            if not new_line.product_uom:
                new_line.product_uom = product.uom_id
            new_line.product_uom_qty = qty
            if price_unit:
                new_line.price_unit = price_unit

            # convert virtual record to create vals
            create_vals = new_line._convert_to_write(new_line._cache)

            # If taxes missing, add product taxes as default
            if 'tax_id' not in create_vals or not create_vals.get('tax_id'):
                product_taxes = product.taxes_id and [(6, 0, product.taxes_id.ids)] or []
                if product_taxes:
                    create_vals['tax_id'] = product_taxes

            # Create the real sale.order.line
            created_line = OrderLine.create(create_vals)
            diagnostics['created_line_id'] = created_line.id
        except Exception as e:
            _logger.exception("Failed to create order line correctly: %s", e)
            diagnostics['create_line_error'] = str(e)
            return {'result': 'failed_to_create_line', 'details': diagnostics}

        # 4) Confirm the order so Odoo creates procurements/pickings
        try:
            order.action_confirm()
        except Exception as e:
            _logger.exception("Failed to confirm order: %s", e)
            diagnostics['confirm_error'] = str(e)
            # keep going to allow diagnostics below

        # 5) Collect picking info
        order._cr.commit() if hasattr(order, '_cr') else None  # commit so pickings are visible in some contexts
        pickings = order.picking_ids.sorted(key='id')
        diagnostics['picking_count'] = len(pickings)
        diagnostics['picking_ids'] = [(p.id, p.name, p.state) for p in pickings]

        
        # Refresh pickings after possible forced creation
        order.invalidate_cache()
        pickings = order.picking_ids.sorted(key='id')
        diagnostics['final_picking_count'] = len(pickings)
        diagnostics['final_picking_ids'] = [(p.id, p.name, p.state) for p in pickings]

        for picking in order.picking_ids:
            if picking.state == 'assigned':
                for move in picking.move_ids_without_package:
                    for move_line in move.move_line_ids:
                        move_line.qty_done = move.product_uom_qty
                picking.button_validate()

        return {'result': 'ok', 'diagnostics': diagnostics}
    

    def instatiate_object(self):
        Order = request.env['sale.order'].sudo()
        OrderLine = request.env['sale.order.line'].sudo()
        ProductTmpl = request.env['product.template'].sudo()
        Product = request.env['product.product'].sudo()
        StockPicking = request.env['stock.picking'].sudo()
        StockMove = request.env['stock.move'].sudo()
        PickingType = request.env['stock.picking.type'].sudo()

        return Order, OrderLine, ProductTmpl, Product, StockPicking, StockMove, PickingType

    @route(route=['/api/v1/post/update-partner-quotation'],
       methods=['POST'], type='json', auth='public', csrf=False)
    @token_required
    @log_request
    def update_partner_quotation(self, **kwargs):
        body = request.jsonrequest or {}
        partner_code = body.get('partner_ref', False)
        admission_ids = body.get('admission_ids')
        partner_obj = request.env['res.partner'].sudo()
        Order = request.env['sale.order'].sudo()
        partner_ids = partner_obj.search([('ref', '=', partner_code)])
        order_ids = Order.search([('x_studio_agsi_order_id', 'in', admission_ids)])
        
        _logger.info('order idssssssssss')
        _logger.info(order_ids)

        max_update = 1060
        number_of_updated = 0
        for order in order_ids:      
            number_of_updated += 1
            if number_of_updated <= max_update:
                try:
                    if order.state in ('draft', 'sent', 'sale'):  # if already confirmed/sale
                        # prefer using action_cancel only if needed; if custom flows exist, this might be adjusted
                        try:
                            if order.state == 'sale':
                                order.action_cancel()
                                # some workflows re-create as draft — we set it back to draft to allow line creation
                                order.write({'state': 'draft'})
                            
                            order.partner_id = partner_ids.id
                            order.action_confirm()
                        except Exception:
                            # fallback: try direct write but log it
                            order.write({'state': 'draft'})
                            
                except Exception as e:
                    _logger.exception("Failed to reset order state: %s", e)



    @route(route=['/api/v1/post/purchase-order'],
           methods=['POST'], type='json', auth='public', csrf=False)
    @token_required
    @log_request
    def update_purchase_order(self, **kwargs):

        body = request.jsonrequest        
        po_number = body.get('po_number')
        attachment_link = body.get('attachment_link')

        validation_api = self.portal_api_validation(body)
        po_obj = request.env['purchase.order']
        if validation_api:
            return {'code' : 401, 'result' : validation_api}
        
        check_po = po_obj.search([('name', '=', po_number)])
        validation_errors = []
        if not check_po:
            
            validation_errors.append({
                    "attribute": 'po_number',
                    "error": 'PO Number Is Not Found'
                })
            return {'code' : 401, 'result' : validation_errors}

        if len(check_po) > 1:
            validation_errors.append({
                    "attribute": 'po_number',
                    "error": 'Found Multiple PO'
                })
            return {'code' : 401, 'result' : validation_errors}

        try:
            message = request.env['mail.message'].create({
                'model': 'purchase.order',
                'res_id': check_po.id,
                'message_type': 'comment',
                'subtype_id': request.env.ref('mail.mt_note').id,  # log note subtype
                'body': attachment_link
                
            })
        except Exception as e:
            return {"error": str(e)}
        
        result = 'success'
        return {'result': result, 'code': 201}
        
        
        
        

        