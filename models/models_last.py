from odoo import models, fields, api, _
from odoo.exceptions import UserError, ValidationError, AccessError
from odoo.tools.float_utils import float_compare, float_is_zero, float_round
from odoo.http import request

import sys, os, traceback

from itertools import groupby
from psycopg2 import OperationalError
import time
import calendar
from datetime import datetime, timedelta, date

import logging
_logger = logging.getLogger(__name__)


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    party_customer = fields.Text(readonly=False, string='3rd Party Customer')
    x_studio_reconcile_model = fields.Many2one('account.reconcile.model', string='Payment Methods',
                                  domain="[]")
    journal_id = fields.Many2one('account.journal', store=True, readonly=False, compute="on_change_x_studio_reconcile_model", string='Register Payment',
                    domain="[('company_id', '=', company_id), ('type', 'in', ('bank', 'cash'))]")
    order_type = fields.Selection([
        ('WEB', 'WEB'),
        ('SOTC', 'SOTC'),
        ('SOTD', 'SOTD'),
    ], string='Order Type')
    
    state = fields.Selection(
        selection_add=[('first_approval', 'Waiting 1st Approval'),('reject', 'Reject')],
    )
    
    is_approver = fields.Boolean(compute="_get_approver")
    
    def _get_approver(self):
        emp_obj = self.env['hr.employee']
        emp_sales = emp_obj.search([('user_id', '=', self.user_id.id)])
        emp_cur_login_id = emp_obj.search([('user_id', '=', self.env.uid)])
        
        if emp_sales.parent_id.id == emp_cur_login_id.id:
            self.is_approver = True
            return
        self.is_approver = False
        return



    def update_name_invoice_line(self, order, payment_reference_nya):
        print(1)
        for order_line in order.order_line:
            last_payment_reference_nya = ''
            for invoice_line in order_line.invoice_lines:
                last_payment_reference_nya = payment_reference_nya + '-' + (order_line.patient_name or '') + '-' + (order_line.booking_id or '')
                self.env.cr.execute(
                    f"""UPDATE account_move_line SET name = '{last_payment_reference_nya}' WHERE id = {invoice_line.id}""")

    def action_draft(self):
        orders = self.filtered(lambda s: s.state in ['cancel', 'sent', 'reject'])
        return orders.write({
            'state': 'draft',
            'signature': False,
            'signed_by': False,
            'signed_on': False,
        })

    

    def assign_account_to_product_discount(self, order):
        for inv in order.invoice_ids:
            main_product_account_id = False
            for inv_line in inv.invoice_line_ids:
                if inv_line.product_id.name != 'Discount Product':
                    main_product_account_id = inv_line.account_id.id
            for inv_line_second in inv.invoice_line_ids:
                if inv_line_second.product_id.name == 'Discount Product':
                    inv_line_second.account_id = main_product_account_id
                    
    
    def detail_line(self, data_dict):
        
        # raise Exception(data_dict)
        
        order_line = data_dict.get('order_line').copy()
        patients = data_dict.get('patient').copy()
        number_of_line = len(order_line)
        number_of_patients = len(patients)
        product_discount = 671
        for index, line in enumerate(order_line):
            if line[2].get('product_id') == product_discount: 
                order_line.pop(index)
             
        vals = {
            'product_id' : '',
            'booking_id' : '',
            'patient_name' : '',
            'product_uom_qty': 1,  # karena setiap patient sudah dipisah linenya, maka qty nya pasti selalu 1
            'price_unit': 0

        }
        if number_of_patients == 1:
            last_vals = []
            for line in order_line:
                vals['product_id'] = line[2].get('product_id')

            for patient in patients:                
                vals['booking_id'] = patient[2].get('booking_id')
                vals['patient_name'] = patient[2].get('patient_name')
            last_vals.append([0,0, vals])
        
        elif number_of_patients > 1:
            last_vals = []
            for line in order_line:                
                patient_pop = patients[:line[2].get('product_uom_qty')]
                
                for patient in patient_pop:      
                    vals = {}       
                    vals['product_id'] = line[2].get('product_id')
                    vals['booking_id'] = patient[2].get('booking_id')
                    vals['patient_name'] = patient[2].get('patient_name')
                    last_vals.append((0,0,vals))
                if patient_pop:
                    del patients[:line[2].get('product_uom_qty')]

        return last_vals
    
    
    def api_post_sotc_with_available_cust(self, body, **kwargs):
        new_sale_order = body.get('data', False)
        uid = kwargs.get('uid', 1)
        validation_errors = []
        sample_date = ''
        booking_id = ''
        patient_name = ''
        email = ''
        try:
            if new_sale_order:
                lines_detail = self.detail_line(new_sale_order)
                
                patient = []
                if not new_sale_order.get('partner_id'):
                    attribute = "partner_id/customer_id/customer_name"
                    message = "Customer is Required (not defined correctly in Request Body)"
                    if new_sale_order.get('customer_id'):
                        new_sale_order['partner_id'] = new_sale_order.pop('customer_id')
                        attribute = "customer_id"
                    elif new_sale_order.get('customer_name'):
                        attribute = "customer_name"
                        domain = [('name', '=', new_sale_order.get('customer_name'))]
                        fields = ['id', 'name']
                        data = request.env['res.partner'].sudo().search_read(
                            domain=domain, fields=fields)
                        if data:
                            new_sale_order['partner_id'] = data[0].get('id')

                new_sale_order.pop('customer_name', None)

                if not new_sale_order.get('order_type'):
                    validation_errors.append({
                        "attribute": 'order_type',
                        "error": 'Order Type is Required (not defined correctly in Request Body)'
                    })
                product_uom_qty = 0

                for line in new_sale_order.get('order_line', []):
                    if not line[2].get('product_id'):
                        attribute = "product_id/product_code/product_name"
                        message = "Product is Required (not defined correctly in Request Body)"
                        if line[2].get('product_code'):
                            attribute = 'product_code'
                            domain = [
                                ('default_code', '=', line[2].get('product_code'))]
                            message = "Product {info} not Found".format(
                                info=line[2].get('product_code'))
                        elif line[2].get('product_name'):
                            domain = [('name', '=', line[2].get('product_name'))]
                            attribute = 'product_name'
                            message = "Product {info} not found".format(
                                info=line[2].get('product_name'))
                        fields = ['id', 'name']
                        data = request.env['product.product'].sudo(
                        ).search_read(domain=domain, fields=fields)
                        if data:
                            line[2]['product_id'] = data[0].get('id')
                    if not line[2].get('product_id'):
                        validation_errors.append({
                            "attribute": attribute,
                            "error": message
                        })
                    line[2].pop('product_name', None)
                    line[2].pop('product_code', None)
                    product_uom_qty = line[2].get('product_uom_qty')

                    if not line[2].get('product_uom_qty'):
                        validation_errors.append({
                            "attribute": 'quantity',
                            "error": 'Product Quantity is Required (not defined correctly in Request Body)'
                        })

                if not new_sale_order.get('order_line'):
                    validation_errors.append({
                        "attribute": 'order_line',
                        "error": 'Sales order line is Required (not defined correctly in Request Body)'
                    })

                if new_sale_order.get('patient', []) not in patient:
                    patient.append(new_sale_order.get('patient', []))
                else:
                    pass

                so_obj = request.env['sale.order'].search(
                    [('x_studio_agsi_order_id', '=', new_sale_order.get('x_studio_agsi_order_id'))])

                # journal_id_ = 0
                # cek_account_journal_in_reconce_model = self.env['account.reconcile.model'].search([('id', '=', new_sale_order['x_studio_reconcile_model'])])
                # for reconce_model in cek_account_journal_in_reconce_model:
                #     journal_id_ = reconce_model.x_studio_journal_bank.id

                # if 'journal_id' not in new_sale_order:
                #     new_sale_order['journal_id'] = journal_id_

                id_so = 0
                sale_order_id = None
                dateorder_datetime_object = ''
                time_now = datetime.now()
                current_time = time_now.strftime("%H:%M:%S")
                current_time_object = datetime.strptime(current_time, "%H:%M:%S")
                dateorder_ = new_sale_order.get('date_order') + " " + current_time
                dateorder_datetime_object = datetime.strptime(dateorder_, "%Y-%m-%d %H:%M:%S")
                date_from_api = new_sale_order.get('date_order')
                date_object_from_api = datetime.strptime(date_from_api, "%Y-%m-%d")
                amount_untaxed = 0
                partner_obj = self.env['res.partner'].search([('id', '=', new_sale_order['partner_id'])])
                for order_line in new_sale_order['order_line']:
                    pricelist = self.env['product.pricelist'].search([('id', '=', new_sale_order['pricelist_id'])])
                    for pricelist_obj in pricelist:
                        for item_ids in pricelist_obj.item_ids:
                            product_pricelist_item = self.env['product.pricelist.item'].search([('id', '=', item_ids.id),
                                                                                                ('product_tmpl_id', '=',
                                                                                                order_line[2][
                                                                                                    'product_id'])
                                                                                                ])

                            for pricelist_item in product_pricelist_item:
                                price_unit = pricelist_item.fixed_price
                                up_dict_price_unit = {'price_unit': price_unit}
                                order_line[2].update(up_dict_price_unit)

                if new_sale_order.get('patient', []):
                    new_sale_order.pop('patient', [])
                    
                new_sale_order['order_line'] = lines_detail

                sale_order_id = self.with_user(uid).create(new_sale_order)
                id_so = sale_order_id.id
                price_unit = 0.0
                for so_line in sale_order_id.order_line:
                    product = so_line.product_id.with_context(
                        partner=partner_obj,
                        quantity=product_uom_qty,
                        date=sale_order_id.date_order,
                        pricelist=sale_order_id.pricelist_id.id,
                        uom=so_line.product_uom.id
                    )
                    price_unit = self.env['account.tax']._fix_tax_included_price_company(
                        so_line._get_display_price(product), so_line.product_id.taxes_id, so_line.tax_id,
                        so_line.company_id)

                    amount_untaxed += so_line.price_subtotal
                    sale_order_id.amount_untaxed = amount_untaxed
                    sale_order_id.amount_total = amount_untaxed

                if so_line:
                    for order_line_so in new_sale_order.get('order_line', []):
                        if price_unit == 0.0:
                            print('order_line_so[2]', order_line_so[2])
                            so_line.price_unit = order_line_so[2]['price_unit']
                        else:
                            print('')
                            print('price_unit', price_unit)
                            so_line.price_unit = price_unit

                sale_order_id.action_confirm()
                do = self.env['stock.picking'].with_context(active_model='sale.order',
                                                                            active_ids=sale_order_id.ids).sudo().with_user(uid).create({
                    'partner_id': sale_order_id.partner_id.id,
                    'location_id': 8,
                    'location_dest_id': 5,
                    'picking_type_id': 2,
                })

                move = self.env['stock.move'].search([('picking_id', '=', do.id-1)])

                for picking in sale_order_id.picking_ids:
                    picking.action_assign()
                    accounting_date = new_sale_order.get('date_order')

                    self.env.cr.execute(
                        f"""UPDATE stock_picking SET accounting_date = '{accounting_date}' WHERE id = {picking.id}""")

                    dateorder_in_view = dateorder_datetime_object + timedelta(hours=7)
                    dateorder_in_view_string = dateorder_in_view.strftime("%Y-%m-%d")
                    dateorder_in_view_date = datetime.strptime(dateorder_in_view_string, "%Y-%m-%d")
                    dateorder_in_view_date_from_api = datetime.strptime(new_sale_order.get('date_order'), "%Y-%m-%d")
                    dateorder_in_view_date_real = dateorder_in_view_date - dateorder_in_view_date_from_api

                    if dateorder_in_view_date_real.days != 0:
                        dateorder_datetime_object_real = dateorder_datetime_object - timedelta(
                            days=dateorder_in_view_date_real.days)
                        self.env.cr.execute(
                            f"""UPDATE stock_picking SET date_done = '{dateorder_datetime_object_real}' WHERE id = {picking.id}""")
                    else:
                        self.env.cr.execute(
                            f"""UPDATE stock_picking SET date_done = '{dateorder_datetime_object}' WHERE id = {picking.id}""")

                    product_tmpl_id = []
                    product_tmpl_id_price = []
                    qty_done = 0
                    Quant = self.env['stock.quant'].sudo()
                    Landed_cost = self.env['stock.landed.cost']
                    for move in picking.move_ids_without_package:
                        
                        self.env.cr.execute(
                            f"""UPDATE stock_move SET state = 'assigned' WHERE picking_id = {picking.id}""")
                        self.env.cr.execute(
                            f"""UPDATE stock_picking SET state = 'assigned' WHERE id = {picking.id}""")
                        for move_line in move.move_line_ids:
                            
                            self.env.cr.execute(
                                f"""UPDATE stock_move_line SET qty_done = {move_line.product_uom_qty} WHERE move_id = {move.id}""")
                            qty_done = move_line.qty_done
                            self.env.cr.execute(
                                f"""UPDATE stock_move_line SET state = 'done' WHERE move_id = {move.id}""")
                            self.env.cr.execute(
                                f"""UPDATE stock_move_line SET product_uom_qty = 0.0 WHERE move_id = {move.id}""")

                            quantity = move_line.product_uom_id._compute_quantity(move_line.qty_done,
                                                                                move_line.move_id.product_id.uom_id,
                                                                                rounding_method='HALF-UP')
                            product_tmpl_id.append(move_line.product_id.product_tmpl_id)
                            product_tmpl_id_price.append(move_line.product_id.product_tmpl_id.standard_price)

                            quants = Quant._gather(move_line.product_id, move_line.location_id, lot_id=move_line.lot_id,
                                                package_id=move_line.package_id, owner_id=move_line.owner_id,
                                                strict=True)

                        for quant in quants:
                            try:
                                with quant._cr.savepoint(flush=False):
                                    self.env.cr.execute(
                                        f"""UPDATE stock_quant SET quantity = {quant.quantity - product_uom_qty} WHERE id = {quant.id}""")

                                    break
                            except OperationalError as e:
                                if e.pgcode == '55P03':
                                    continue
                                else:
                                    # Because savepoint doesn't flush, we need to invalidate the cache
                                    # when there is a error raise from the write (other than lock-error)
                                    quant.clear_caches()
                                    raise
                        self.env.cr.execute(
                            f"""UPDATE stock_move SET state = 'done' WHERE picking_id = {picking.id}""")
                        self.env.cr.execute(
                            f"""UPDATE stock_move SET product_uom_qty = 0.0 WHERE picking_id = {picking.id}""")

                        for so_line_id in move.sale_line_id:
                            so_line_id.qty_delivered = move_line.product_uom_qty

                    self.env.cr.execute(
                        f"""UPDATE stock_picking SET state = 'done' WHERE id = {picking.id}""")
                    stock_move = []
                    data_valuation = []
                    for move in picking.move_lines:
                        if move not in stock_move:
                            stock_move.append(move)

                    sale_journal = self.env['account.journal'].search([('type', '=', 'sale')])

                    for stock_move_obj in stock_move:
                        if stock_move_obj.product_id.product_tmpl_id.standard_price == 0:
                            valuation_layer = self.env['stock.valuation.layer'].create({
                                'value': -stock_move_obj.product_id.product_tmpl_id.standard_price,
                                'unit_cost': stock_move_obj.product_id.product_tmpl_id.standard_price,
                                'quantity': -product_uom_qty,
                                'create_date': date_object_from_api,
                                'remaining_qty': 0,
                                'description': picking.name + " - " + stock_move_obj.product_id.name,
                                'stock_move_id': stock_move_obj.id,
                                'product_id': stock_move_obj.product_id.id,
                                'company_id': picking.company_id.id,
                            })
                            data_valuation.append(valuation_layer)

                            date_done_from_picking = self.env['stock.picking'].search([('id', '=', picking.id)])

                            check_valuation = self.env.cr.execute(
                                f"""UPDATE stock_valuation_layer SET create_date = '{date_object_from_api - timedelta(hours=7)}' WHERE id = {valuation_layer.id}""")

                        else:
                            valuation_layer = self.env['stock.valuation.layer'].create({
                                'value': -stock_move_obj.product_id.product_tmpl_id.standard_price,
                                'unit_cost': stock_move_obj.product_id.product_tmpl_id.standard_price,
                                'quantity': -product_uom_qty,
                                'create_date': picking.date_done,
                                'remaining_qty': 0,
                                'description': picking.name + " - " + stock_move_obj.product_id.name,
                                'stock_move_id': stock_move_obj.id,
                                'account_move_id': sale_order_id.invoice_ids.id,
                                'product_id': stock_move_obj.product_id.id,
                                'company_id': picking.company_id.id,
                            })
                            data_valuation.append(valuation_layer)

                            check_valuation = self.env.cr.execute(
                                f"""UPDATE stock_valuation_layer SET create_date = '{date_object_from_api - timedelta(hours=7)}' WHERE id = {valuation_layer.id}""")
                sale_journal = self.env['account.journal'].search([('type', '=', 'sale')])
                create_inv = self.env['sale.advance.payment.inv'].with_context(active_model='sale.order',
                                                                            active_ids=sale_order_id.ids).sudo().create(
                    {
                        'advance_payment_method': 'delivered'
                    })
                # updated 3 july - change id of journal to cust inv
                inv_id = create_inv.create_invoices_gsi(product_uom_qty, sale_journal.id, date_object_from_api)
                
                list_of_journal = []
                
                self.assign_account_to_product_discount(sale_order_id)

                for invoice in sale_order_id.invoice_ids:
                    # invoice.write({'line_patient_detail_ids' : lines_detail})  # add patient detail
                    self.env.cr.execute(
                        f"""UPDATE account_move SET journal_id = {sale_journal.id} WHERE id = {invoice.id}""")
                    invoice.action_post()
                    inv_date = date_object_from_api
                    invoice.date = inv_date
                    invoice.invoice_date_due = inv_date
                    inv_date_month_list = inv_date.month
                    inv_date_month_year = inv_date.year
                    count_of_days = calendar.monthrange(inv_date_month_year, inv_date_month_list)
                    date_from = str(inv_date_month_year) + '-' + str(inv_date_month_list) + '-' + '01'
                    date_to = str(inv_date_month_year) + '-' + str(inv_date_month_list) + '-' + str(count_of_days[1])
                    inv_date_month_list_ = str(inv_date_month_list)
                    inv_name = invoice.name
                    list_name_of_bill = self.env['account.move'].search(
                        [])
                    list_of_seq = []
                    list_of_seq_int = []
                    hasil_akhir_list = []
                    hitung_bill = 0
                    seq_number_next = 0
                    if len(inv_date_month_list_) == 1:
                        prefix_name = 'INV' + '/' + str(inv_date_month_year) + '/' + '0' + str(
                            inv_date_month_list) + '/'
                    elif len(inv_date_month_list_) == 2:
                        prefix_name = 'INV' + '/' + str(inv_date_month_year) + '/' + str(inv_date_month_list) + '/'

                    acc_move_obj = self.env['account.move'].search([('sequence_prefix', '=', prefix_name)], limit=1,
                                                                order='sequence_number desc')
                    if acc_move_obj:
                        for acc_move_obj_loop in acc_move_obj:
                            seq_number_next = acc_move_obj_loop.sequence_number
                            list_of_seq.append(str(seq_number_next))

                            list_of_seq.sort()
                            if invoice.date != acc_move_obj.date:
                                for list_of_seq_str in list_of_seq:
                                    if len(list_of_seq_str) == 1:
                                        list_of_seq_0 = int(max(list_of_seq)) + 1
                                        list_of_seq_1 = 000 + list_of_seq_0
                                    else:
                                        list_of_seq_1 = int(max(list_of_seq)) + 1
                            elif invoice.name != acc_move_obj.name:
                                for list_of_seq_str in list_of_seq:
                                    if len(list_of_seq_str) == 1:
                                        list_of_seq_0 = int(max(list_of_seq)) + 1
                                        list_of_seq_1 = 000 + list_of_seq_0
                                    else:
                                        list_of_seq_1 = int(max(list_of_seq)) + 1
                            else:
                                for list_of_seq_str in list_of_seq:
                                    if len(list_of_seq_str) == 1:
                                        list_of_seq_0 = int(max(list_of_seq))
                                        list_of_seq_1 = 000 + list_of_seq_0
                                    else:
                                        list_of_seq_1 = int(max(list_of_seq))

                    else:
                        list_of_seq.append('0000')

                        list_of_seq.sort()
                        if invoice.date != acc_move_obj.date:
                            list_of_seq_1 = int(max(list_of_seq)) + 1
                        else:
                            list_of_seq_1 = int(max(list_of_seq))

                    hasil_inv_name1 = ''
                    zfill_inv_name1 = str(list_of_seq_1)
                    len_of_zfill_inv_name1 = len(zfill_inv_name1)
                    len_of_name = len(max(list_of_seq))
                    kurangi = len_of_name - len_of_zfill_inv_name1
                    hasil_inv_name1 = zfill_inv_name1.zfill(4)
                    self.env.cr.execute(
                        f"""UPDATE account_move SET sequence_number = {int(hasil_inv_name1)} WHERE id = {invoice.id}""")
                    if len(inv_date_month_list_) == 1:
                        str_name = inv_name[0:9] + '0' + inv_date_month_list_ + '/' + hasil_inv_name1
                    elif len(inv_date_month_list_) == 2:
                        str_name = inv_name[0:9] + inv_date_month_list_ + '/' + hasil_inv_name1

                    invoice.name = str_name

                    for so_obj_1 in sale_order_id:
                        if so_obj_1.party_customer != False and so_obj_1.x_studio_agsi_order_id != False:
                            payment_reference_nya = invoice.name + ' - ' + str(
                                so_obj_1.x_studio_agsi_order_id) + ': ' + str(
                                so_obj_1.party_customer)
                        elif so_obj_1.party_customer == False and so_obj_1.x_studio_agsi_order_id != False:
                            payment_reference_nya = invoice.name + ' - ' + str(so_obj_1.x_studio_agsi_order_id)
                        elif so_obj_1.party_customer != False and so_obj_1.x_studio_agsi_order_id == False:
                            payment_reference_nya = invoice.name + ': ' + str(so_obj_1.party_customer)
                        else:
                            payment_reference_nya = invoice.name

                    self.env.cr.execute(
                        f"""UPDATE account_move SET payment_reference = '{payment_reference_nya}', sequence_prefix = '{prefix_name}' WHERE id = {invoice.id}""")

                    # for move_line_1 in invoice.line_ids:
                    #     self.env.cr.execute(
                    #         f"""UPDATE account_move_line SET name = '{payment_reference_nya}' WHERE id = {move_line_1.id}""")
                        
                    # for order_line in so_obj_1.order_line:
                    #     last_payment_reference_nya = ''
                    #     for invoice_line in order_line.invoice_lines:
                    #         last_payment_reference_nya = payment_reference_nya + order_line.patient_name
                    #         self.env.cr.execute(
                    #             f"""UPDATE account_move_line SET name = '{last_payment_reference_nya}' WHERE id = {invoice_line.id}""")
                    
                    self.update_name_invoice_line(so_obj_1, payment_reference_nya)

                    self.env.cr.execute(
                        f"""UPDATE account_move SET invoice_date = '{new_sale_order.get('date_order')}', date = '{new_sale_order.get('date_order')}' WHERE id = {invoice.id}""")
                    for line_ids_inv in invoice.line_ids:
                        line_ids_inv.date = new_sale_order.get('date_order')

                    for patient_data in patient:
                        for data_patient in patient_data:
                            if 'invoice_number' not in data_patient[2] and 'partner_name' not in data_patient[2] and 'order_id' not in data_patient[2]:
                                data_patient[2]['invoice_number'] = invoice.name
                                data_patient[2]['order_id'] = sale_order_id.x_studio_agsi_order_id
                                data_patient[2]['partner_name'] = invoice.partner_id.name

                            self.env['patient.table'].with_user(uid).create(data_patient[2])

                dateorder_in_view = dateorder_datetime_object + timedelta(hours=7)
                dateorder_in_view_string = dateorder_in_view.strftime("%Y-%m-%d")
                dateorder_in_view_date = datetime.strptime(dateorder_in_view_string, "%Y-%m-%d")
                dateorder_in_view_date_from_api = datetime.strptime(new_sale_order.get('date_order'), "%Y-%m-%d")
                dateorder_in_view_date_real = dateorder_in_view_date - dateorder_in_view_date_from_api

                if dateorder_in_view_date_real.days != 0:
                    dateorder_datetime_object_real = dateorder_datetime_object - timedelta(days=dateorder_in_view_date_real.days)
                    self.env.cr.execute(
                        f"""UPDATE sale_order SET date_order = '{dateorder_datetime_object_real}' WHERE id = {id_so}""")
                else:
                    self.env.cr.execute(
                        f"""UPDATE sale_order SET date_order = '{dateorder_datetime_object}' WHERE id = {id_so}""")
                self.env.cr.commit()
                if validation_errors:
                    return {'error': {'code': 401, 'message': validation_errors, }}

                return {
                    "order_number": sale_order_id.name,
                    "status_order": sale_order_id.state,
                    "invoice_status": sale_order_id.invoice_status
                }
        except Exception as err:
            _logger.info("errrrrrrrrrr")
            _logger.info(err)
            exc_type, exc_obj, exc_tb = sys.exc_info()
            fname = os.path.split(exc_tb.tb_frame.f_code.co_filename)[1]
            _logger.info(exc_type, fname, exc_tb.tb_lineno)
            print ('completeddddd', exc_tb.tb_frame.f_code)
            return {"err" : str(err)}
    def api_post_sotc(self, create_cust, body, **kwargs):
        new_sale_order = body.get('data', False)
        uid = kwargs.get('uid', 1)
        validation_errors = []
        sample_date = ''
        booking_id = ''
        patient_name = ''
        email = ''
        if new_sale_order:
            lines_detail = self.detail_line(new_sale_order)
            
            patient = []
            if not new_sale_order.get('partner_id'):
                attribute = "partner_id/customer_id/customer_name"
                message = "Customer is Required (not defined correctly in Request Body)"
                if new_sale_order.get('customer_id'):
                    new_sale_order['partner_id'] = new_sale_order.pop('customer_id')
                    attribute = "customer_id"
                elif new_sale_order.get('customer_name'):
                    attribute = "customer_name"
                    domain = [('name', '=', new_sale_order.get('customer_name'))]
                    fields = ['id', 'name']
                    data = request.env['res.partner'].sudo().search_read(
                        domain=domain, fields=fields)
                    if not create_cust and data:
                        new_sale_order['partner_id'] = data[0].get('id')
                    else:
                        new_sale_order['partner_id'] = create_cust.id

            new_sale_order.pop('customer_name', None)

            if not new_sale_order.get('order_type'):
                validation_errors.append({
                    "attribute": 'order_type',
                    "error": 'Order Type is Required (not defined correctly in Request Body)'
                })
            product_uom_qty = 0
            for line in new_sale_order.get('order_line', []):
                if not line[2].get('product_id'):
                    attribute = "product_id/product_code/product_name"
                    message = "Product is Required (not defined correctly in Request Body)"
                    if line[2].get('product_code'):
                        attribute = 'product_code'
                        domain = [
                            ('default_code', '=', line[2].get('product_code'))]
                        message = "Product {info} not Found".format(
                            info=line[2].get('product_code'))
                    elif line[2].get('product_name'):
                        domain = [('name', '=', line[2].get('product_name'))]
                        attribute = 'product_name'
                        message = "Product {info} not found".format(
                            info=line[2].get('product_name'))
                    fields = ['id', 'name']
                    data = request.env['product.product'].sudo(
                    ).search_read(domain=domain, fields=fields)
                    if data:
                        line[2]['product_id'] = data[0].get('id')
                if not line[2].get('product_id'):
                    validation_errors.append({
                        "attribute": attribute,
                        "error": message
                    })
                line[2].pop('product_name', None)
                line[2].pop('product_code', None)
                product_uom_qty = line[2].get('product_uom_qty')
                if not line[2].get('product_uom_qty'):
                    validation_errors.append({
                        "attribute": 'quantity',
                        "error": 'Product Quantity is Required (not defined correctly in Request Body)'
                    })

            if not new_sale_order.get('order_line'):
                validation_errors.append({
                    "attribute": 'invoice_line_ids',
                    "error": 'Invoice Line is Required (not defined correctly in Request Body)'
                })

            if new_sale_order.get('patient', []) not in patient:
                patient.append(new_sale_order.get('patient', []))
            else:
                pass

            so_obj = request.env['sale.order'].search(
                [('x_studio_agsi_order_id', '=', new_sale_order.get('x_studio_agsi_order_id'))])

            # journal_id_ = 0
            # cek_account_journal_in_reconce_model = self.env['account.reconcile.model'].search(
            #     [('id', '=', new_sale_order['x_studio_reconcile_model'])])
            # for reconce_model in cek_account_journal_in_reconce_model:
            #     journal_id_ = reconce_model.x_studio_journal_bank.id

            # if 'journal_id' not in new_sale_order:
            #     new_sale_order['journal_id'] = journal_id_

            id_so = 0
            sale_order_id = None
            time_now = datetime.now()
            current_time = time_now.strftime("%H:%M:%S")
            current_time_object = datetime.strptime(current_time, "%H:%M:%S")
            dateorder_ = new_sale_order.get('date_order') + " " + current_time
            dateorder_datetime_object = datetime.strptime(dateorder_, "%Y-%m-%d %H:%M:%S")
            date_from_api = new_sale_order.get('date_order')
            date_object_from_api = datetime.strptime(date_from_api, "%Y-%m-%d")
            amount_untaxed = 0
            partner_obj = self.env['res.partner'].search([('id', '=', new_sale_order['partner_id'])])
            for order_line in new_sale_order['order_line']:
                pricelist = self.env['product.pricelist'].search([('id', '=', new_sale_order['pricelist_id'])])
                for pricelist_obj in pricelist:
                    for item_ids in pricelist_obj.item_ids:
                        product_pricelist_item = self.env['product.pricelist.item'].search([('id', '=', item_ids.id),
                                                                                            ('product_tmpl_id', '=',
                                                                                             order_line[2][
                                                                                                 'product_id'])
                                                                                            ])

                        for pricelist_item in product_pricelist_item:
                            price_unit = pricelist_item.fixed_price
                            up_dict_price_unit = {'price_unit': price_unit}
                            order_line[2].update(up_dict_price_unit)

            if new_sale_order.get('patient', []):
                new_sale_order.pop('patient', [])
                
            new_sale_order['order_line'] = lines_detail

            sale_order_id = self.with_user(uid).create(new_sale_order)
            id_so = sale_order_id.id
            price_unit = 0.0
            for so_line in sale_order_id.order_line:
                product = so_line.product_id.with_context(
                    partner=partner_obj,
                    quantity=product_uom_qty,
                    date=sale_order_id.date_order,
                    pricelist=sale_order_id.pricelist_id.id,
                    uom=so_line.product_uom.id
                )
                price_unit = self.env['account.tax']._fix_tax_included_price_company(
                    so_line._get_display_price(product), so_line.product_id.taxes_id, so_line.tax_id,
                    so_line.company_id)

                amount_untaxed += so_line.price_subtotal
                sale_order_id.amount_untaxed = amount_untaxed
                sale_order_id.amount_total = amount_untaxed

            if so_line:
                for order_line_so in new_sale_order.get('order_line', []):
                    if price_unit == 0.0:
                        print('order_line_so[2]', order_line_so[2])
                        so_line.price_unit = order_line_so[2]['price_unit']
                    else:
                        print('')
                        print('price_unit', price_unit)
                        so_line.price_unit = price_unit
            sale_order_id.action_confirm()
            do = self.env['stock.picking'].with_context(active_model='sale.order',
                                                        active_ids=sale_order_id.ids).sudo().with_user(uid).create({
                'partner_id': sale_order_id.partner_id.id,
                'location_id': 8,
                'location_dest_id': 5,
                'picking_type_id': 2,
            })

            move = self.env['stock.move'].search([('picking_id', '=', do.id - 1)])

            for picking in sale_order_id.picking_ids:
                picking.action_assign()
                accounting_date = new_sale_order.get('date_order')

                self.env.cr.execute(
                    f"""UPDATE stock_picking SET accounting_date = '{accounting_date}' WHERE id = {picking.id}""")

                dateorder_in_view = dateorder_datetime_object + timedelta(hours=7)
                dateorder_in_view_string = dateorder_in_view.strftime("%Y-%m-%d")
                dateorder_in_view_date = datetime.strptime(dateorder_in_view_string, "%Y-%m-%d")
                dateorder_in_view_date_from_api = datetime.strptime(new_sale_order.get('date_order'), "%Y-%m-%d")
                dateorder_in_view_date_real = dateorder_in_view_date - dateorder_in_view_date_from_api

                if dateorder_in_view_date_real.days != 0:
                    dateorder_datetime_object_real = dateorder_datetime_object - timedelta(
                        days=dateorder_in_view_date_real.days)
                    self.env.cr.execute(
                        f"""UPDATE stock_picking SET date_done = '{dateorder_datetime_object_real}' WHERE id = {picking.id}""")
                else:
                    self.env.cr.execute(
                        f"""UPDATE stock_picking SET date_done = '{dateorder_datetime_object}' WHERE id = {picking.id}""")

                product_tmpl_id = []
                product_tmpl_id_price = []
                qty_done = 0
                Quant = self.env['stock.quant'].sudo()
                Landed_cost = self.env['stock.landed.cost']
                for move in picking.move_ids_without_package:
                    self.env.cr.execute(
                        f"""UPDATE stock_move SET state = 'assigned' WHERE picking_id = {picking.id}""")
                    self.env.cr.execute(
                        f"""UPDATE stock_picking SET state = 'assigned' WHERE id = {picking.id}""")
                    for move_line in move.move_line_ids:
                        self.env.cr.execute(
                            f"""UPDATE stock_move_line SET qty_done = {move_line.product_uom_qty} WHERE move_id = {move.id}""")
                        qty_done = move_line.qty_done
                        self.env.cr.execute(
                            f"""UPDATE stock_move_line SET state = 'done' WHERE move_id = {move.id}""")
                        self.env.cr.execute(
                            f"""UPDATE stock_move_line SET product_uom_qty = 0.0 WHERE move_id = {move.id}""")
                        quantity = move_line.product_uom_id._compute_quantity(move_line.qty_done,
                                                                            move_line.move_id.product_id.uom_id,
                                                                            rounding_method='HALF-UP')
                        product_tmpl_id.append(move_line.product_id.product_tmpl_id)
                        product_tmpl_id_price.append(move_line.product_id.product_tmpl_id.standard_price)

                        quants = Quant._gather(move_line.product_id, move_line.location_id, lot_id=move_line.lot_id,
                                            package_id=move_line.package_id, owner_id=move_line.owner_id,
                                            strict=True)

                    for quant in quants:
                        try:
                            with quant._cr.savepoint(flush=False):
                                self.env.cr.execute(
                                    f"""UPDATE stock_quant SET quantity = {quant.quantity - product_uom_qty} WHERE id = {quant.id}""")

                                break
                        except OperationalError as e:
                            if e.pgcode == '55P03':
                                continue
                            else:
                                # Because savepoint doesn't flush, we need to invalidate the cache
                                # when there is a error raise from the write (other than lock-error)
                                quant.clear_caches()
                                raise
                    self.env.cr.execute(
                        f"""UPDATE stock_move SET state = 'done' WHERE picking_id = {picking.id}""")
                    self.env.cr.execute(
                        f"""UPDATE stock_move SET product_uom_qty = 0.0 WHERE picking_id = {picking.id}""")
                    for so_line_id in move.sale_line_id:
                        so_line_id.qty_delivered = move_line.product_uom_qty

                self.env.cr.execute(
                    f"""UPDATE stock_picking SET state = 'done' WHERE id = {picking.id}""")
                stock_move = []
                data_valuation = []
                for move in picking.move_lines:
                    if move not in stock_move:
                        stock_move.append(move)

                for stock_move_obj in stock_move:
                    if stock_move_obj.product_id.product_tmpl_id.standard_price == 0:
                        valuation_layer = self.env['stock.valuation.layer'].create({
                            'value': -stock_move_obj.product_id.product_tmpl_id.standard_price,
                            'unit_cost': stock_move_obj.product_id.product_tmpl_id.standard_price,
                            'quantity': -product_uom_qty,
                            'remaining_qty': 0,
                            'description': picking.name + " - " + stock_move_obj.product_id.name,
                            'stock_move_id': stock_move_obj.id,
                            'product_id': stock_move_obj.product_id.id,
                            'company_id': picking.company_id.id,
                        })
                        data_valuation.append(valuation_layer)
                        check_valuation = self.env.cr.execute(
                            f"""UPDATE stock_valuation_layer SET create_date = '{date_object_from_api - timedelta(hours=7)}' WHERE id = {valuation_layer.id}""")
                    else:
                        valuation_layer = self.env['stock.valuation.layer'].create({
                            'value': -stock_move_obj.product_id.product_tmpl_id.standard_price,
                            'unit_cost': stock_move_obj.product_id.product_tmpl_id.standard_price,
                            'quantity': -product_uom_qty,
                            'remaining_qty': 0,
                            'description': picking.name + " - " + stock_move_obj.product_id.name,
                            'stock_move_id': stock_move_obj.id,
                            'account_move_id': sale_order_id.invoice_ids.id,
                            'product_id': stock_move_obj.product_id.id,
                            'company_id': picking.company_id.id,
                        })
                        data_valuation.append(valuation_layer)
                        check_valuation = self.env.cr.execute(
                            f"""UPDATE stock_valuation_layer SET create_date = '{date_object_from_api - timedelta(hours=7)}' WHERE id = {valuation_layer.id}""")

            sale_journal = self.env['account.journal'].search([('type', '=', 'sale')])
            create_inv = self.env['sale.advance.payment.inv'].with_context(active_model='sale.order',
                                                                           active_ids=sale_order_id.ids).sudo().create(
                {
                    'advance_payment_method': 'delivered'
                })
            create_inv.create_invoices_gsi(product_uom_qty, sale_journal.id, date_object_from_api)
            list_of_journal = []

            ### overwrite account of product discount in invoice
            self.assign_account_to_product_discount(sale_order_id)
            

            for invoice in sale_order_id.invoice_ids:
                # invoice.write({'line_patient_detail_ids' : lines_detail})  # add patient detail
                self._cr.execute(
                    f"""UPDATE account_move SET journal_id = {sale_journal.id} WHERE id = {invoice.id}""")
                invoice.action_post()
                inv_date = date_object_from_api
                invoice.date = inv_date
                invoice.invoice_date_due = inv_date
                inv_date_month_list = inv_date.month
                inv_date_month_year = inv_date.year
                count_of_days = calendar.monthrange(inv_date_month_year, inv_date_month_list)
                date_from = str(inv_date_month_year) + '-' + str(inv_date_month_list) + '-' + '01'
                date_to = str(inv_date_month_year) + '-' + str(inv_date_month_list) + '-' + str(count_of_days[1])
                inv_date_month_list_ = str(inv_date_month_list)
                inv_name = invoice.name
                list_name_of_bill = self.env['account.move'].search(
                    [])
                list_of_seq = []
                list_of_seq_int = []
                hasil_akhir_list = []
                hitung_bill = 0
                seq_number_next = 0
                if len(inv_date_month_list_) == 1:
                    prefix_name = 'INV' + '/' + str(inv_date_month_year) + '/' + '0' + str(
                        inv_date_month_list) + '/'
                elif len(inv_date_month_list_) == 2:
                    prefix_name = 'INV' + '/' + str(inv_date_month_year) + '/' + str(inv_date_month_list) + '/'

                acc_move_obj = self.env['account.move'].search([('sequence_prefix', '=', prefix_name)], limit=1,
                                                               order='sequence_number desc')
                if acc_move_obj:
                    for acc_move_obj_loop in acc_move_obj:
                        seq_number_next = acc_move_obj_loop.sequence_number
                        list_of_seq.append(str(seq_number_next))

                        list_of_seq.sort()
                        if invoice.date != acc_move_obj.date:
                            for list_of_seq_str in list_of_seq:
                                if len(list_of_seq_str) == 1:
                                    list_of_seq_0 = int(max(list_of_seq)) + 1
                                    list_of_seq_1 = 000 + list_of_seq_0
                                else:
                                    list_of_seq_1 = int(max(list_of_seq)) + 1
                        elif invoice.name != acc_move_obj.name:
                            for list_of_seq_str in list_of_seq:
                                if len(list_of_seq_str) == 1:
                                    list_of_seq_0 = int(max(list_of_seq)) + 1
                                    list_of_seq_1 = 000 + list_of_seq_0
                                else:
                                    list_of_seq_1 = int(max(list_of_seq)) + 1
                        else:
                            for list_of_seq_str in list_of_seq:
                                if len(list_of_seq_str) == 1:
                                    list_of_seq_0 = int(max(list_of_seq))
                                    list_of_seq_1 = 000 + list_of_seq_0
                                else:
                                    list_of_seq_1 = int(max(list_of_seq))

                else:
                    list_of_seq.append('0000')

                    list_of_seq.sort()
                    if invoice.date != acc_move_obj.date:
                        list_of_seq_1 = int(max(list_of_seq)) + 1
                    else:
                        list_of_seq_1 = int(max(list_of_seq))

                hasil_inv_name1 = ''
                zfill_inv_name1 = str(list_of_seq_1)
                len_of_zfill_inv_name1 = len(zfill_inv_name1)
                len_of_name = len(max(list_of_seq))
                kurangi = len_of_name - len_of_zfill_inv_name1
                hasil_inv_name1 = zfill_inv_name1.zfill(4)
                self.env.cr.execute(
                    f"""UPDATE account_move SET sequence_number = {int(hasil_inv_name1)} WHERE id = {invoice.id}""")
                if len(inv_date_month_list_) == 1:
                    str_name = inv_name[0:9] + '0' + inv_date_month_list_ + '/' + hasil_inv_name1
                elif len(inv_date_month_list_) == 2:
                    str_name = inv_name[0:9] + inv_date_month_list_ + '/' + hasil_inv_name1

                invoice.name = str_name
                invoice.sequence_prefix = prefix_name
                for so_obj_1 in sale_order_id:
                    if so_obj_1.party_customer != False and so_obj_1.x_studio_agsi_order_id != False:
                        payment_reference_nya = invoice.name + ' - ' + str(
                            so_obj_1.x_studio_agsi_order_id) + ': ' + str(
                            so_obj_1.party_customer)
                    elif so_obj_1.party_customer == False and so_obj_1.x_studio_agsi_order_id != False:
                        payment_reference_nya = invoice.name + ' - ' + str(so_obj_1.x_studio_agsi_order_id)
                    elif so_obj_1.party_customer != False and so_obj_1.x_studio_agsi_order_id == False:
                        payment_reference_nya = invoice.name + ': ' + str(so_obj_1.party_customer)
                    else:
                        payment_reference_nya = invoice.name

                self.env.cr.execute(
                    f"""UPDATE account_move SET payment_reference = '{payment_reference_nya}', sequence_prefix = '{prefix_name}' WHERE id = {invoice.id}""")

                # for move_line_1 in invoice.line_ids:
                #     self.env.cr.execute(
                #         f"""UPDATE account_move_line SET name = '{payment_reference_nya}' WHERE id = {move_line_1.id}""")
                
                self.update_name_invoice_line(so_obj_1, payment_reference_nya)

                self.env.cr.execute(
                    f"""UPDATE account_move SET invoice_date = '{new_sale_order.get('date_order')}', date = '{new_sale_order.get('date_order')}' WHERE id = {invoice.id}""")
                for line_ids_inv in invoice.line_ids:
                    line_ids_inv.date = new_sale_order.get('date_order')

                for patient_data in patient:
                    for data_patient in patient_data:
                        if 'invoice_number' not in data_patient[2] and 'partner_name' not in data_patient[2] and 'order_id' not in data_patient[2]:
                            data_patient[2]['invoice_number'] = invoice.name
                            data_patient[2]['order_id'] = sale_order_id.x_studio_agsi_order_id
                            data_patient[2]['partner_name'] = invoice.partner_id.name

                        self.env['patient.table'].with_user(uid).create(data_patient[2])

            dateorder_in_view = dateorder_datetime_object + timedelta(hours=7)
            dateorder_in_view_string = dateorder_in_view.strftime("%Y-%m-%d")
            dateorder_in_view_date = datetime.strptime(dateorder_in_view_string, "%Y-%m-%d")
            dateorder_in_view_date_from_api = datetime.strptime(new_sale_order.get('date_order'), "%Y-%m-%d")
            dateorder_in_view_date_real = dateorder_in_view_date - dateorder_in_view_date_from_api

            if dateorder_in_view_date_real.days != 0:
                dateorder_datetime_object_real = dateorder_datetime_object - timedelta(
                    days=dateorder_in_view_date_real.days)
                self.env.cr.execute(
                    f"""UPDATE sale_order SET date_order = '{dateorder_datetime_object_real}' WHERE id = {id_so}""")
            else:
                self.env.cr.execute(
                    f"""UPDATE sale_order SET date_order = '{dateorder_datetime_object}' WHERE id = {id_so}""")
            self.env.cr.commit()
            if validation_errors:
                return {'error': {'code': 401, 'message': validation_errors, }}

            return {
                "order_number": sale_order_id.name,
                "status_order": sale_order_id.state,
                "invoice_status": sale_order_id.invoice_status
            }

    # Function to convert
    def listToString(s):

        # initialize an empty string
        str1 = ""

        # traverse in the string
        for ele in s:
            str1 += ele

            # return string
        return str1

    def api_post_sotd_with_available_cust(self, body, **kwargs):
        new_sale_order = body.get('data', False)
        uid = kwargs.get('uid', 1)
        validation_errors = []
        sample_date = ''
        booking_id = ''
        patient_name = ''
        email = ''
        if new_sale_order:
            lines_detail = self.detail_line(new_sale_order)
            
            patient = []
            if not new_sale_order.get('partner_id'):
                attribute = "partner_id/customer_id/customer_name"
                message = "Customer is Required (not defined correctly in Request Body)"
                if new_sale_order.get('customer_id'):
                    new_sale_order['partner_id'] = new_sale_order.pop('customer_id')
                    attribute = "customer_id"
                elif new_sale_order.get('customer_name'):
                    attribute = "customer_name"
                    domain = [('name', '=', new_sale_order.get('customer_name'))]
                    fields = ['id', 'name']
                    data = request.env['res.partner'].sudo().search_read(
                        domain=domain, fields=fields)
                    if data:
                        new_sale_order['partner_id'] = data[0].get('id')

            new_sale_order.pop('customer_name', None)

            if not new_sale_order.get('order_type'):
                validation_errors.append({
                    "attribute": 'order_type',
                    "error": 'Order Type is Required (not defined correctly in Request Body)'
                })
            product_uom_qty = 0
            for line in new_sale_order.get('order_line', []):
                if not line[2].get('product_id'):
                    attribute = "product_id/product_code/product_name"
                    message = "Product is Required (not defined correctly in Request Body)"
                    if line[2].get('product_code'):
                        attribute = 'product_code'
                        domain = [
                            ('default_code', '=', line[2].get('product_code'))]
                        message = "Product {info} not Found".format(
                            info=line[2].get('product_code'))
                    elif line[2].get('product_name'):
                        domain = [('name', '=', line[2].get('product_name'))]
                        attribute = 'product_name'
                        message = "Product {info} not found".format(
                            info=line[2].get('product_name'))
                    fields = ['id', 'name']
                    data = request.env['product.product'].sudo(
                    ).search_read(domain=domain, fields=fields)
                    if data:
                        line[2]['product_id'] = data[0].get('id')
                if not line[2].get('product_id'):
                    validation_errors.append({
                        "attribute": attribute,
                        "error": message
                    })
                line[2].pop('product_name', None)
                line[2].pop('product_code', None)
                product_uom_qty = line[2].get('product_uom_qty')
                if not line[2].get('product_uom_qty'):
                    validation_errors.append({
                        "attribute": 'quantity',
                        "error": 'Product Quantity is Required (not defined correctly in Request Body)'
                    })

            if not new_sale_order.get('order_line'):
                validation_errors.append({
                    "attribute": 'invoice_line_ids',
                    "error": 'Invoice Line is Required (not defined correctly in Request Body)'
                })

            if new_sale_order.get('patient', []) not in patient:
                patient.append(new_sale_order.get('patient', []))
            else:
                pass

            so_obj = request.env['sale.order'].search(
                [('x_studio_agsi_order_id', '=', new_sale_order.get('x_studio_agsi_order_id'))])

            # journal_id_ = 0
            # cek_account_journal_in_reconce_model = self.env['account.reconcile.model'].search(
            #     [('id', '=', new_sale_order['x_studio_reconcile_model'])])
            # for reconce_model in cek_account_journal_in_reconce_model:
            #     journal_id_ = reconce_model.x_studio_journal_bank.id

            # if 'journal_id' not in new_sale_order:
            #     new_sale_order['journal_id'] = journal_id_

            id_so = 0
            sale_order_id = None
            time_now = datetime.now()
            current_time = time_now.strftime("%H:%M:%S")
            current_time_object = datetime.strptime(current_time, "%H:%M:%S")
            dateorder_ = new_sale_order.get('date_order') + " " + current_time
            dateorder_datetime_object = datetime.strptime(dateorder_, "%Y-%m-%d %H:%M:%S")
            date_from_api = new_sale_order.get('date_order')
            date_object_from_api = datetime.strptime(date_from_api, "%Y-%m-%d")
            amount_untaxed = 0
            partner_obj = self.env['res.partner'].search([('id', '=', new_sale_order['partner_id'])])
            for order_line in new_sale_order['order_line']:
                pricelist = self.env['product.pricelist'].search([('id', '=', new_sale_order['pricelist_id'])])
                for pricelist_obj in pricelist:
                    for item_ids in pricelist_obj.item_ids:
                        product_pricelist_item = self.env['product.pricelist.item'].search([('id', '=', item_ids.id),
                                                                                            ('product_tmpl_id', '=',
                                                                                             order_line[2][
                                                                                                 'product_id'])
                                                                                            ])

                        for pricelist_item in product_pricelist_item:
                            price_unit = pricelist_item.fixed_price
                            up_dict_price_unit = {'price_unit': price_unit}
                            order_line[2].update(up_dict_price_unit)

            if new_sale_order.get('patient', []):
                new_sale_order.pop('patient', [])

            new_sale_order['order_line'] = lines_detail
            
            sale_order_id = self.with_user(uid).create(new_sale_order)
            id_so = sale_order_id.id
            price_unit = 0.0
            for so_line in sale_order_id.order_line:
                product = so_line.product_id.with_context(
                    partner=partner_obj,
                    quantity=product_uom_qty,
                    date=sale_order_id.date_order,
                    pricelist=sale_order_id.pricelist_id.id,
                    uom=so_line.product_uom.id
                )
                price_unit = self.env['account.tax']._fix_tax_included_price_company(
                    so_line._get_display_price(product), so_line.product_id.taxes_id, so_line.tax_id,
                    so_line.company_id)

                amount_untaxed += so_line.price_subtotal
                sale_order_id.amount_untaxed = amount_untaxed
                sale_order_id.amount_total = amount_untaxed

            if so_line:
                for order_line_so in new_sale_order.get('order_line', []):
                    if price_unit == 0.0:
                        print('order_line_so[2]', order_line_so[2])
                        so_line.price_unit = order_line_so[2]['price_unit']
                    else:
                        print('')
                        print('price_unit', price_unit)
                        so_line.price_unit = price_unit
            sale_order_id.action_confirm()
            do = self.env['stock.picking'].with_context(active_model='sale.order',
                                                        active_ids=sale_order_id.ids).sudo().with_user(uid).create({
                'partner_id': sale_order_id.partner_id.id,
                'location_id': 8,
                'location_dest_id': 5,
                'picking_type_id': 2,
            })

            move = self.env['stock.move'].search([('picking_id', '=', do.id - 1)])

            for picking in sale_order_id.picking_ids:
                picking.action_assign()
                accounting_date = new_sale_order.get('date_order')

                self.env.cr.execute(
                    f"""UPDATE stock_picking SET accounting_date = '{accounting_date}' WHERE id = {picking.id}""")

                dateorder_in_view = dateorder_datetime_object + timedelta(hours=7)
                dateorder_in_view_string = dateorder_in_view.strftime("%Y-%m-%d")
                dateorder_in_view_date = datetime.strptime(dateorder_in_view_string, "%Y-%m-%d")
                dateorder_in_view_date_from_api = datetime.strptime(new_sale_order.get('date_order'), "%Y-%m-%d")
                dateorder_in_view_date_real = dateorder_in_view_date - dateorder_in_view_date_from_api

                if dateorder_in_view_date_real.days != 0:
                    dateorder_datetime_object_real = dateorder_datetime_object - timedelta(
                        days=dateorder_in_view_date_real.days)
                    self.env.cr.execute(
                        f"""UPDATE stock_picking SET date_done = '{dateorder_datetime_object_real}' WHERE id = {picking.id}""")
                else:
                    self.env.cr.execute(
                        f"""UPDATE stock_picking SET date_done = '{dateorder_datetime_object}' WHERE id = {picking.id}""")

                product_tmpl_id = []
                product_tmpl_id_price = []
                qty_done = 0
                Quant = self.env['stock.quant'].sudo()
                Landed_cost = self.env['stock.landed.cost']
                for move in picking.move_ids_without_package:
                    self.env.cr.execute(
                        f"""UPDATE stock_move SET state = 'assigned' WHERE picking_id = {picking.id}""")
                    self.env.cr.execute(
                        f"""UPDATE stock_picking SET state = 'assigned' WHERE id = {picking.id}""")
                    for move_line in move.move_line_ids:
                        self.env.cr.execute(
                            f"""UPDATE stock_move_line SET qty_done = {move_line.product_uom_qty} WHERE move_id = {move.id}""")
                        qty_done = move_line.qty_done
                        self.env.cr.execute(
                            f"""UPDATE stock_move_line SET state = 'done' WHERE move_id = {move.id}""")
                        self.env.cr.execute(
                            f"""UPDATE stock_move_line SET product_uom_qty = 0.0 WHERE move_id = {move.id}""")
                        quantity = move_line.product_uom_id._compute_quantity(move_line.qty_done,
                                                                            move_line.move_id.product_id.uom_id,
                                                                            rounding_method='HALF-UP')
                        product_tmpl_id.append(move_line.product_id.product_tmpl_id)
                        product_tmpl_id_price.append(move_line.product_id.product_tmpl_id.standard_price)

                        quants = Quant._gather(move_line.product_id, move_line.location_id, lot_id=move_line.lot_id,
                                            package_id=move_line.package_id, owner_id=move_line.owner_id,
                                            strict=True)

                    for quant in quants:
                        try:
                            with quant._cr.savepoint(flush=False):
                                self.env.cr.execute(
                                    f"""UPDATE stock_quant SET quantity = {quant.quantity - product_uom_qty} WHERE id = {quant.id}""")

                                break
                        except OperationalError as e:
                            if e.pgcode == '55P03':
                                continue
                            else:
                                # Because savepoint doesn't flush, we need to invalidate the cache
                                # when there is a error raise from the write (other than lock-error)
                                quant.clear_caches()
                                raise
                    self.env.cr.execute(
                        f"""UPDATE stock_move SET state = 'done' WHERE picking_id = {picking.id}""")
                    self.env.cr.execute(
                        f"""UPDATE stock_move SET product_uom_qty = 0.0 WHERE picking_id = {picking.id}""")
                    for so_line_id in move.sale_line_id:
                        so_line_id.qty_delivered = move_line.product_uom_qty

                self.env.cr.execute(
                    f"""UPDATE stock_picking SET state = 'done' WHERE id = {picking.id}""")
                stock_move = []
                data_valuation = []
                for move in picking.move_lines:
                    if move not in stock_move:
                        stock_move.append(move)

                for stock_move_obj in stock_move:
                    if stock_move_obj.product_id.product_tmpl_id.standard_price == 0:
                        valuation_layer = self.env['stock.valuation.layer'].create({
                            'value': -stock_move_obj.product_id.product_tmpl_id.standard_price,
                            'unit_cost': stock_move_obj.product_id.product_tmpl_id.standard_price,
                            'quantity': -product_uom_qty,
                            'remaining_qty': 0,
                            'description': picking.name + " - " + stock_move_obj.product_id.name,
                            'stock_move_id': stock_move_obj.id,
                            'product_id': stock_move_obj.product_id.id,
                            'company_id': picking.company_id.id,
                        })
                        data_valuation.append(valuation_layer)
                        check_valuation = self.env.cr.execute(
                            f"""UPDATE stock_valuation_layer SET create_date = '{date_object_from_api - timedelta(hours=7)}' WHERE id = {valuation_layer.id}""")
                    else:
                        valuation_layer = self.env['stock.valuation.layer'].create({
                            'value': -stock_move_obj.product_id.product_tmpl_id.standard_price,
                            'unit_cost': stock_move_obj.product_id.product_tmpl_id.standard_price,
                            'quantity': -product_uom_qty,
                            'remaining_qty': 0,
                            'description': picking.name + " - " + stock_move_obj.product_id.name,
                            'stock_move_id': stock_move_obj.id,
                            'account_move_id': sale_order_id.invoice_ids.id,
                            'product_id': stock_move_obj.product_id.id,
                            'company_id': picking.company_id.id,
                        })
                        data_valuation.append(valuation_layer)
                        check_valuation = self.env.cr.execute(
                            f"""UPDATE stock_valuation_layer SET create_date = '{date_object_from_api - timedelta(hours=7)}' WHERE id = {valuation_layer.id}""")

            sale_journal = self.env['account.journal'].search([('type', '=', 'sale')])
            create_inv = self.env['sale.advance.payment.inv'].with_context(active_model='sale.order',
                                                                           active_ids=sale_order_id.ids).sudo().create(
                {
                    'advance_payment_method': 'delivered'
                })
            create_inv.create_invoices_gsi(product_uom_qty, sale_journal.id, date_object_from_api)
            line_gsi_id = []
            current_payment_amount = 0
            invoices_name = ''
            list_of_journal = []

            # added 8 Maret 2022
            invoice = self.env['account.move']
            # end of adding

            ### overwrite account of product discount in invoice
            self.assign_account_to_product_discount(sale_order_id)

            for invoice in sale_order_id.invoice_ids:
                # invoice.write({'line_patient_detail_ids' : lines_detail})  # add patient detail
                invoice = invoice
                self.env.cr.execute(
                    f"""UPDATE account_move SET journal_id = {sale_journal.id} WHERE id = {invoice.id}""")
                invoices_name = invoice.name
                invoice.action_post()
                inv_date = date_object_from_api
                invoice.date = inv_date
                invoice.invoice_date_due = inv_date
                inv_date_month_list = inv_date.month
                inv_date_month_year = inv_date.year
                count_of_days = calendar.monthrange(inv_date_month_year, inv_date_month_list)
                date_from = str(inv_date_month_year) + '-' + str(inv_date_month_list) + '-' + '01'
                date_to = str(inv_date_month_year) + '-' + str(inv_date_month_list) + '-' + str(count_of_days[1])
                inv_date_month_list_ = str(inv_date_month_list)
                inv_name = invoice.name
                list_name_of_bill = self.env['account.move'].search(
                    [])
                list_of_seq = []
                list_of_seq_int = []
                hasil_akhir_list = []
                hitung_bill = 0
                seq_number_next = 0
                if len(inv_date_month_list_) == 1:
                    prefix_name = 'INV' + '/' + str(inv_date_month_year) + '/' + '0' + str(
                        inv_date_month_list) + '/'
                elif len(inv_date_month_list_) == 2:
                    prefix_name = 'INV' + '/' + str(inv_date_month_year) + '/' + str(inv_date_month_list) + '/'

                acc_move_obj = self.env['account.move'].search([('sequence_prefix', '=', prefix_name)], limit=1,
                                                               order='sequence_number desc')
                if acc_move_obj:
                    for acc_move_obj_loop in acc_move_obj:
                        seq_number_next = acc_move_obj_loop.sequence_number
                        list_of_seq.append(str(seq_number_next))

                        list_of_seq.sort()
                        if invoice.date != acc_move_obj.date:
                            for list_of_seq_str in list_of_seq:
                                if len(list_of_seq_str) == 1:
                                    list_of_seq_0 = int(max(list_of_seq)) + 1
                                    list_of_seq_1 = 000 + list_of_seq_0
                                else:
                                    list_of_seq_1 = int(max(list_of_seq)) + 1
                        elif invoice.name != acc_move_obj.name:
                            for list_of_seq_str in list_of_seq:
                                if len(list_of_seq_str) == 1:
                                    list_of_seq_0 = int(max(list_of_seq)) + 1
                                    list_of_seq_1 = 000 + list_of_seq_0
                                else:
                                    list_of_seq_1 = int(max(list_of_seq)) + 1
                        else:
                            for list_of_seq_str in list_of_seq:
                                if len(list_of_seq_str) == 1:
                                    list_of_seq_0 = int(max(list_of_seq))
                                    list_of_seq_1 = 000 + list_of_seq_0
                                else:
                                    list_of_seq_1 = int(max(list_of_seq))

                else:
                    list_of_seq.append('0000')

                    list_of_seq.sort()
                    if invoice.date != acc_move_obj.date:
                        list_of_seq_1 = int(max(list_of_seq)) + 1
                    else:
                        list_of_seq_1 = int(max(list_of_seq))

                hasil_inv_name1 = ''
                zfill_inv_name1 = str(list_of_seq_1)
                len_of_zfill_inv_name1 = len(zfill_inv_name1)
                len_of_name = len(max(list_of_seq))
                kurangi = len_of_name - len_of_zfill_inv_name1
                hasil_inv_name1 = zfill_inv_name1.zfill(4)
                self.env.cr.execute(
                    f"""UPDATE account_move SET sequence_number = {int(hasil_inv_name1)} WHERE id = {invoice.id}""")
                if len(inv_date_month_list_) == 1:
                    str_name = inv_name[0:9] + '0' + inv_date_month_list_ + '/' + hasil_inv_name1
                elif len(inv_date_month_list_) == 2:
                    str_name = inv_name[0:9] + inv_date_month_list_ + '/' + hasil_inv_name1

                invoice.name = str_name
                invoice.sequence_prefix = prefix_name
                for so_obj_1 in sale_order_id:
                    if so_obj_1.party_customer != False and so_obj_1.x_studio_agsi_order_id != False:
                        payment_reference_nya = invoice.name + ' - ' + str(
                            so_obj_1.x_studio_agsi_order_id) + ': ' + str(
                            so_obj_1.party_customer)
                    elif so_obj_1.party_customer == False and so_obj_1.x_studio_agsi_order_id != False:
                        payment_reference_nya = invoice.name + ' - ' + str(so_obj_1.x_studio_agsi_order_id)
                    elif so_obj_1.party_customer != False and so_obj_1.x_studio_agsi_order_id == False:
                        payment_reference_nya = invoice.name + ': ' + str(so_obj_1.party_customer)
                    else:
                        payment_reference_nya = invoice.name

                self.env.cr.execute(
                    f"""UPDATE account_move SET payment_reference = '{payment_reference_nya}', sequence_prefix = '{prefix_name}' WHERE id = {invoice.id}""")

                # for move_line_1 in invoice.line_ids:
                #     self.env.cr.execute(
                #         f"""UPDATE account_move_line SET name = '{payment_reference_nya}' WHERE id = {move_line_1.id}""")
                
                self.update_name_invoice_line(so_obj_1, payment_reference_nya)

                self.env.cr.execute(
                    f"""UPDATE account_move SET invoice_date = '{new_sale_order.get('date_order')}', date = '{new_sale_order.get('date_order')}' WHERE id = {invoice.id}""")
                for line_ids_inv in invoice.line_ids:
                    line_ids_inv.date = new_sale_order.get('date_order')

            for patient_data in patient:
                for data_patient in patient_data:
                    if 'invoice_number' not in data_patient[2] and 'partner_name' not in data_patient[2] and 'order_id' not in data_patient[2]:
                        data_patient[2]['invoice_number'] = invoice.name
                        data_patient[2]['order_id'] = sale_order_id.x_studio_agsi_order_id
                        data_patient[2]['partner_name'] = invoice.partner_id.name

                    self.env['patient.table'].with_user(uid).create(data_patient[2])

            dateorder_in_view = dateorder_datetime_object + timedelta(hours=7)
            dateorder_in_view_string = dateorder_in_view.strftime("%Y-%m-%d")
            dateorder_in_view_date = datetime.strptime(dateorder_in_view_string, "%Y-%m-%d")
            dateorder_in_view_date_from_api = datetime.strptime(new_sale_order.get('date_order'), "%Y-%m-%d")
            dateorder_in_view_date_real = dateorder_in_view_date - dateorder_in_view_date_from_api

            if dateorder_in_view_date_real.days != 0:
                dateorder_datetime_object_real = dateorder_datetime_object - timedelta(
                    days=dateorder_in_view_date_real.days)
                self.env.cr.execute(
                    f"""UPDATE sale_order SET date_order = '{dateorder_datetime_object_real}' WHERE id = {id_so}""")
            else:
                self.env.cr.execute(
                    f"""UPDATE sale_order SET date_order = '{dateorder_datetime_object}' WHERE id = {id_so}""")
            self.env.cr.commit()
            if validation_errors:
                return {'error': {'code': 401, 'message': validation_errors, }}

            return {
                "order_number": sale_order_id.name,
                "status_order": sale_order_id.state,
                "invoice_status": sale_order_id.invoice_status
            }

    def api_post_sotd(self, create_cust, body, **kwargs):
        new_sale_order = body.get('data', False)
        uid = kwargs.get('uid', 1)
        validation_errors = []
        sample_date = ''
        booking_id = ''
        patient_name = ''
        email = ''
        if new_sale_order:
            lines_detail = self.detail_line(new_sale_order)
            patient = []
            if not new_sale_order.get('partner_id'):
                attribute = "partner_id/customer_id/customer_name"
                message = "Customer is Required (not defined correctly in Request Body)"
                if new_sale_order.get('customer_id'):
                    new_sale_order['partner_id'] = new_sale_order.pop('customer_id')
                    attribute = "customer_id"
                elif new_sale_order.get('customer_name'):
                    attribute = "customer_name"
                    domain = [('name', '=', new_sale_order.get('customer_name'))]
                    fields = ['id', 'name']
                    data = request.env['res.partner'].sudo().search_read(
                        domain=domain, fields=fields)
                    if not create_cust and data:
                        new_sale_order['partner_id'] = data[0].get('id')
                    else:
                        new_sale_order['partner_id'] = create_cust.id

            new_sale_order.pop('customer_name', None)

            if not new_sale_order.get('order_type'):
                validation_errors.append({
                    "attribute": 'order_type',
                    "error": 'Order Type is Required (not defined correctly in Request Body)'
                })
            product_uom_qty = 0
            for line in new_sale_order.get('order_line', []):
                if not line[2].get('product_id'):
                    attribute = "product_id/product_code/product_name"
                    message = "Product is Required (not defined correctly in Request Body)"
                    if line[2].get('product_code'):
                        attribute = 'product_code'
                        domain = [
                            ('default_code', '=', line[2].get('product_code'))]
                        message = "Product {info} not Found".format(
                            info=line[2].get('product_code'))
                    elif line[2].get('product_name'):
                        domain = [('name', '=', line[2].get('product_name'))]
                        attribute = 'product_name'
                        message = "Product {info} not found".format(
                            info=line[2].get('product_name'))
                    fields = ['id', 'name']
                    data = request.env['product.product'].sudo(
                    ).search_read(domain=domain, fields=fields)
                    if data:
                        line[2]['product_id'] = data[0].get('id')
                if not line[2].get('product_id'):
                    validation_errors.append({
                        "attribute": attribute,
                        "error": message
                    })
                line[2].pop('product_name', None)
                line[2].pop('product_code', None)
                product_uom_qty = line[2].get('product_uom_qty')
                if not line[2].get('product_uom_qty'):
                    validation_errors.append({
                        "attribute": 'quantity',
                        "error": 'Product Quantity is Required (not defined correctly in Request Body)'
                    })

            if not new_sale_order.get('order_line'):
                validation_errors.append({
                    "attribute": 'invoice_line_ids',
                    "error": 'Invoice Line is Required (not defined correctly in Request Body)'
                })

            if new_sale_order.get('patient', []) not in patient:
                patient.append(new_sale_order.get('patient', []))
            else:
                pass

            so_obj = request.env['sale.order'].search(
                [('x_studio_agsi_order_id', '=', new_sale_order.get('x_studio_agsi_order_id'))])

            # journal_id_ = 0
            # cek_account_journal_in_reconce_model = self.env['account.reconcile.model'].search(
            #     [('id', '=', new_sale_order['x_studio_reconcile_model'])])
            # for reconce_model in cek_account_journal_in_reconce_model:
            #     journal_id_ = reconce_model.x_studio_journal_bank.id

            # if 'journal_id' not in new_sale_order:
            #     new_sale_order['journal_id'] = journal_id_

            id_so = 0
            sale_order_id = None
            time_now = datetime.now()
            current_time = time_now.strftime("%H:%M:%S")
            current_time_object = datetime.strptime(current_time, "%H:%M:%S")
            dateorder_ = new_sale_order.get('date_order') + " " + current_time
            dateorder_datetime_object = datetime.strptime(dateorder_, "%Y-%m-%d %H:%M:%S")
            date_from_api = new_sale_order.get('date_order')
            date_object_from_api = datetime.strptime(date_from_api, "%Y-%m-%d")
            amount_untaxed = 0
            partner_obj = self.env['res.partner'].search([('id', '=', new_sale_order['partner_id'])])
            for order_line in new_sale_order['order_line']:
                pricelist = self.env['product.pricelist'].search([('id', '=', new_sale_order['pricelist_id'])])
                for pricelist_obj in pricelist:
                    for item_ids in pricelist_obj.item_ids:
                        product_pricelist_item = self.env['product.pricelist.item'].search([('id', '=', item_ids.id),
                                                                                            ('product_tmpl_id', '=',
                                                                                             order_line[2][
                                                                                                 'product_id'])
                                                                                            ])

                        for pricelist_item in product_pricelist_item:
                            price_unit = pricelist_item.fixed_price
                            up_dict_price_unit = {'price_unit': price_unit}
                            order_line[2].update(up_dict_price_unit)

            if new_sale_order.get('patient', []):
                new_sale_order.pop('patient', [])
                
            new_sale_order['order_line'] = lines_detail

            sale_order_id = self.with_user(uid).create(new_sale_order)
            id_so = sale_order_id.id
            price_unit = 0.0
            for so_line in sale_order_id.order_line:
                product = so_line.product_id.with_context(
                    partner=partner_obj,
                    quantity=product_uom_qty,
                    date=sale_order_id.date_order,
                    pricelist=sale_order_id.pricelist_id.id,
                    uom=so_line.product_uom.id
                )
                price_unit = self.env['account.tax']._fix_tax_included_price_company(
                    so_line._get_display_price(product), so_line.product_id.taxes_id, so_line.tax_id,
                    so_line.company_id)

                amount_untaxed += so_line.price_subtotal
                sale_order_id.amount_untaxed = amount_untaxed
                sale_order_id.amount_total = amount_untaxed

            if so_line:
                for order_line_so in new_sale_order.get('order_line', []):
                    if price_unit == 0.0:
                        print('order_line_so[2]', order_line_so[2])
                        so_line.price_unit = order_line_so[2]['price_unit']
                    else:
                        print('')
                        print('price_unit', price_unit)
                        so_line.price_unit = price_unit
            sale_order_id.action_confirm()
            do = self.env['stock.picking'].with_context(active_model='sale.order',
                                                        active_ids=sale_order_id.ids).sudo().with_user(uid).create({
                'partner_id': sale_order_id.partner_id.id,
                'location_id': 8,
                'location_dest_id': 5,
                'picking_type_id': 2,
            })

            move = self.env['stock.move'].search([('picking_id', '=', do.id - 1)])

            for picking in sale_order_id.picking_ids:
                picking.action_assign()
                accounting_date = new_sale_order.get('date_order')

                self.env.cr.execute(
                    f"""UPDATE stock_picking SET accounting_date = '{accounting_date}' WHERE id = {picking.id}""")

                dateorder_in_view = dateorder_datetime_object + timedelta(hours=7)
                dateorder_in_view_string = dateorder_in_view.strftime("%Y-%m-%d")
                dateorder_in_view_date = datetime.strptime(dateorder_in_view_string, "%Y-%m-%d")
                dateorder_in_view_date_from_api = datetime.strptime(new_sale_order.get('date_order'), "%Y-%m-%d")
                dateorder_in_view_date_real = dateorder_in_view_date - dateorder_in_view_date_from_api

                if dateorder_in_view_date_real.days != 0:
                    dateorder_datetime_object_real = dateorder_datetime_object - timedelta(
                        days=dateorder_in_view_date_real.days)
                    self.env.cr.execute(
                        f"""UPDATE stock_picking SET date_done = '{dateorder_datetime_object_real}' WHERE id = {picking.id}""")
                else:
                    self.env.cr.execute(
                        f"""UPDATE stock_picking SET date_done = '{dateorder_datetime_object}' WHERE id = {picking.id}""")

                product_tmpl_id = []
                product_tmpl_id_price = []
                qty_done = 0
                Quant = self.env['stock.quant'].sudo()
                Landed_cost = self.env['stock.landed.cost']
                for move in picking.move_ids_without_package:
                    self.env.cr.execute(
                        f"""UPDATE stock_move SET state = 'assigned' WHERE picking_id = {picking.id}""")
                    self.env.cr.execute(
                        f"""UPDATE stock_picking SET state = 'assigned' WHERE id = {picking.id}""")
                    for move_line in move.move_line_ids:
                        self.env.cr.execute(
                            f"""UPDATE stock_move_line SET qty_done = {move_line.product_uom_qty} WHERE move_id = {move.id}""")
                        qty_done = move_line.qty_done
                        self.env.cr.execute(
                            f"""UPDATE stock_move_line SET state = 'done' WHERE move_id = {move.id}""")
                        self.env.cr.execute(
                            f"""UPDATE stock_move_line SET product_uom_qty = 0.0 WHERE move_id = {move.id}""")
                        quantity = move_line.product_uom_id._compute_quantity(move_line.qty_done,
                                                                            move_line.move_id.product_id.uom_id,
                                                                            rounding_method='HALF-UP')
                        product_tmpl_id.append(move_line.product_id.product_tmpl_id)
                        product_tmpl_id_price.append(move_line.product_id.product_tmpl_id.standard_price)

                        quants = Quant._gather(move_line.product_id, move_line.location_id, lot_id=move_line.lot_id,
                                            package_id=move_line.package_id, owner_id=move_line.owner_id,
                                            strict=True)

                    for quant in quants:
                        try:
                            with quant._cr.savepoint(flush=False):
                                self.env.cr.execute(
                                    f"""UPDATE stock_quant SET quantity = {quant.quantity - product_uom_qty} WHERE id = {quant.id}""")

                                break
                        except OperationalError as e:
                            if e.pgcode == '55P03':
                                continue
                            else:
                                # Because savepoint doesn't flush, we need to invalidate the cache
                                # when there is a error raise from the write (other than lock-error)
                                quant.clear_caches()
                                raise
                    self.env.cr.execute(
                        f"""UPDATE stock_move SET state = 'done' WHERE picking_id = {picking.id}""")
                    self.env.cr.execute(
                        f"""UPDATE stock_move SET product_uom_qty = 0.0 WHERE picking_id = {picking.id}""")
                    for so_line_id in move.sale_line_id:
                        so_line_id.qty_delivered = move_line.product_uom_qty

                self.env.cr.execute(
                    f"""UPDATE stock_picking SET state = 'done' WHERE id = {picking.id}""")
                stock_move = []
                data_valuation = []
                for move in picking.move_lines:
                    if move not in stock_move:
                        stock_move.append(move)

                for stock_move_obj in stock_move:
                    if stock_move_obj.product_id.product_tmpl_id.standard_price == 0:
                        valuation_layer = self.env['stock.valuation.layer'].create({
                            'value': -stock_move_obj.product_id.product_tmpl_id.standard_price,
                            'unit_cost': stock_move_obj.product_id.product_tmpl_id.standard_price,
                            'quantity': -product_uom_qty,
                            'remaining_qty': 0,
                            'description': picking.name + " - " + stock_move_obj.product_id.name,
                            'stock_move_id': stock_move_obj.id,
                            'product_id': stock_move_obj.product_id.id,
                            'company_id': picking.company_id.id,
                        })
                        data_valuation.append(valuation_layer)
                        check_valuation = self.env.cr.execute(
                            f"""UPDATE stock_valuation_layer SET create_date = '{date_object_from_api - timedelta(hours=7)}' WHERE id = {valuation_layer.id}""")
                    else:
                        valuation_layer = self.env['stock.valuation.layer'].create({
                            'value': -stock_move_obj.product_id.product_tmpl_id.standard_price,
                            'unit_cost': stock_move_obj.product_id.product_tmpl_id.standard_price,
                            'quantity': -product_uom_qty,
                            'remaining_qty': 0,
                            'description': picking.name + " - " + stock_move_obj.product_id.name,
                            'stock_move_id': stock_move_obj.id,
                            'account_move_id': sale_order_id.invoice_ids.id,
                            'product_id': stock_move_obj.product_id.id,
                            'company_id': picking.company_id.id,
                        })
                        data_valuation.append(valuation_layer)
                        check_valuation = self.env.cr.execute(
                            f"""UPDATE stock_valuation_layer SET create_date = '{date_object_from_api - timedelta(hours=7)}' WHERE id = {valuation_layer.id}""")

            sale_journal = self.env['account.journal'].search([('type', '=', 'sale')])
            create_inv = self.env['sale.advance.payment.inv'].with_context(active_model='sale.order',
                                                                           active_ids=sale_order_id.ids).sudo().create(
                {
                    'advance_payment_method': 'delivered'
                })
            create_inv.create_invoices_gsi(product_uom_qty, sale_journal.id, date_object_from_api)
            line_gsi_id = []
            current_payment_amount = 0
            list_of_journal = []

            ### overwrite account of product discount in invoice
            self.assign_account_to_product_discount(sale_order_id)
            
            for invoice in sale_order_id.invoice_ids:
                self.env.cr.execute(
                    f"""UPDATE account_move SET journal_id = {sale_journal.id} WHERE id = {invoice.id}""")
                invoice.action_post()
                inv_date = date_object_from_api
                invoice.date = inv_date
                invoice.invoice_date_due = inv_date
                inv_date_month_list = inv_date.month
                inv_date_month_year = inv_date.year
                count_of_days = calendar.monthrange(inv_date_month_year, inv_date_month_list)
                date_from = str(inv_date_month_year) + '-' + str(inv_date_month_list) + '-' + '01'
                date_to = str(inv_date_month_year) + '-' + str(inv_date_month_list) + '-' + str(count_of_days[1])
                inv_date_month_list_ = str(inv_date_month_list)
                inv_name = invoice.name
                list_name_of_bill = self.env['account.move'].search(
                    [])
                list_of_seq = []
                list_of_seq_int = []
                hasil_akhir_list = []
                hitung_bill = 0
                seq_number_next = 0
                if len(inv_date_month_list_) == 1:
                    prefix_name = 'INV' + '/' + str(inv_date_month_year) + '/' + '0' + str(
                        inv_date_month_list) + '/'
                elif len(inv_date_month_list_) == 2:
                    prefix_name = 'INV' + '/' + str(inv_date_month_year) + '/' + str(inv_date_month_list) + '/'

                acc_move_obj = self.env['account.move'].search([('sequence_prefix', '=', prefix_name)], limit=1,
                                                               order='sequence_number desc')
                if acc_move_obj:
                    for acc_move_obj_loop in acc_move_obj:
                        seq_number_next = acc_move_obj_loop.sequence_number
                        list_of_seq.append(str(seq_number_next))

                        list_of_seq.sort()
                        if invoice.date != acc_move_obj.date:
                            for list_of_seq_str in list_of_seq:
                                if len(list_of_seq_str) == 1:
                                    list_of_seq_0 = int(max(list_of_seq)) + 1
                                    list_of_seq_1 = 000 + list_of_seq_0
                                else:
                                    list_of_seq_1 = int(max(list_of_seq)) + 1
                        elif invoice.name != acc_move_obj.name:
                            for list_of_seq_str in list_of_seq:
                                if len(list_of_seq_str) == 1:
                                    list_of_seq_0 = int(max(list_of_seq)) + 1
                                    list_of_seq_1 = 000 + list_of_seq_0
                                else:
                                    list_of_seq_1 = int(max(list_of_seq)) + 1
                        else:
                            for list_of_seq_str in list_of_seq:
                                if len(list_of_seq_str) == 1:
                                    list_of_seq_0 = int(max(list_of_seq))
                                    list_of_seq_1 = 000 + list_of_seq_0
                                else:
                                    list_of_seq_1 = int(max(list_of_seq))

                else:
                    list_of_seq.append('0000')

                    list_of_seq.sort()
                    if invoice.date != acc_move_obj.date:
                        list_of_seq_1 = int(max(list_of_seq)) + 1
                    else:
                        list_of_seq_1 = int(max(list_of_seq))

                hasil_inv_name1 = ''
                zfill_inv_name1 = str(list_of_seq_1)
                len_of_zfill_inv_name1 = len(zfill_inv_name1)
                len_of_name = len(max(list_of_seq))
                kurangi = len_of_name - len_of_zfill_inv_name1
                hasil_inv_name1 = zfill_inv_name1.zfill(4)
                self.env.cr.execute(
                    f"""UPDATE account_move SET sequence_number = {int(hasil_inv_name1)} WHERE id = {invoice.id}""")
                if len(inv_date_month_list_) == 1:
                    str_name = inv_name[0:9] + '0' + inv_date_month_list_ + '/' + hasil_inv_name1
                elif len(inv_date_month_list_) == 2:
                    str_name = inv_name[0:9] + inv_date_month_list_ + '/' + hasil_inv_name1

                invoice.name = str_name
                invoice.sequence_prefix = prefix_name
                for so_obj_1 in sale_order_id:
                    if so_obj_1.party_customer != False and so_obj_1.x_studio_agsi_order_id != False:
                        payment_reference_nya = invoice.name + ' - ' + str(
                            so_obj_1.x_studio_agsi_order_id) + ': ' + str(
                            so_obj_1.party_customer)
                    elif so_obj_1.party_customer == False and so_obj_1.x_studio_agsi_order_id != False:
                        payment_reference_nya = invoice.name + ' - ' + str(so_obj_1.x_studio_agsi_order_id)
                    elif so_obj_1.party_customer != False and so_obj_1.x_studio_agsi_order_id == False:
                        payment_reference_nya = invoice.name + ': ' + str(so_obj_1.party_customer)
                    else:
                        payment_reference_nya = invoice.name

                self.env.cr.execute(
                    f"""UPDATE account_move SET payment_reference = '{payment_reference_nya}', sequence_prefix = '{prefix_name}' WHERE id = {invoice.id}""")

                # for move_line_1 in invoice.line_ids:
                #     self.env.cr.execute(
                #         f"""UPDATE account_move_line SET name = '{payment_reference_nya}' WHERE id = {move_line_1.id}""")
                    
                self.update_name_invoice_line(so_obj_1, payment_reference_nya)

                self.env.cr.execute(
                    f"""UPDATE account_move SET invoice_date = '{new_sale_order.get('date_order')}', date = '{new_sale_order.get('date_order')}' WHERE id = {invoice.id}""")
                for line_ids_inv in invoice.line_ids:
                    line_ids_inv.date = new_sale_order.get('date_order')

            for patient_data in patient:
                for data_patient in patient_data:
                    if 'invoice_number' not in data_patient[2] and 'partner_name' not in data_patient[2] and 'order_id' not in data_patient[2]:
                        data_patient[2]['invoice_number'] = invoice.name
                        data_patient[2]['order_id'] = sale_order_id.x_studio_agsi_order_id
                        data_patient[2]['partner_name'] = invoice.partner_id.name

                    self.env['patient.table'].with_user(uid).create(data_patient[2])

            dateorder_in_view = dateorder_datetime_object + timedelta(hours=7)
            dateorder_in_view_string = dateorder_in_view.strftime("%Y-%m-%d")
            dateorder_in_view_date = datetime.strptime(dateorder_in_view_string, "%Y-%m-%d")
            dateorder_in_view_date_from_api = datetime.strptime(new_sale_order.get('date_order'), "%Y-%m-%d")
            dateorder_in_view_date_real = dateorder_in_view_date - dateorder_in_view_date_from_api

            if dateorder_in_view_date_real.days != 0:
                dateorder_datetime_object_real = dateorder_datetime_object - timedelta(
                    days=dateorder_in_view_date_real.days)
                self.env.cr.execute(
                    f"""UPDATE sale_order SET date_order = '{dateorder_datetime_object_real}' WHERE id = {id_so}""")
            else:
                self.env.cr.execute(
                    f"""UPDATE sale_order SET date_order = '{dateorder_datetime_object}' WHERE id = {id_so}""")
            self.env.cr.commit()
            if validation_errors:
                return {'error': {'code': 401, 'message': validation_errors, }}

            return {
                "order_number": sale_order_id.name,
                "status_order": sale_order_id.state,
                "invoice_status": sale_order_id.invoice_status
            }

    def api_validation(self, new_sale_order):
        validation_errors = []
        if new_sale_order:
            if not new_sale_order.get('x_studio_agsi_order_id'):
                validation_errors.append({
                    "attribute": 'x_studio_agsi_order_id',
                    "error": 'aGSI Order ID is Required (not defined correctly in Request Body)'
                })
            elif not new_sale_order.get('order_type'):
                validation_errors.append({
                    "attribute": 'order_type',
                    "error": 'Order Type is Required (not defined correctly in Request Body)'
                })
            elif not new_sale_order.get('order_line'):
                validation_errors.append({
                    "attribute": 'order_line',
                    "error": 'Order Line is Required (not defined correctly in Request Body)'
                })
            elif not new_sale_order.get('pricelist_id'):
                validation_errors.append({
                    "attribute": 'Pricelist',
                    "error": 'Pricelist is Required (not defined correctly in Request Body)'
                })
            elif new_sale_order.get('pricelist_id'):
                pricelist = self.env['product.pricelist'].search([('id', '=', new_sale_order['pricelist_id'])])
                if not pricelist:
                    validation_errors.append({
                    "attribute": 'pricelist',
                    "error": 'Pricelist ID not found'
                })
            so_obj = request.env['sale.order'].search([('x_studio_agsi_order_id', '=', new_sale_order.get('x_studio_agsi_order_id'))])
            if so_obj:
                validation_errors.append({
                    "attribute": 'x_studio_agsi_order_id',
                    "error": 'Order ID already exists in Sales Order %s' % so_obj.name
                })

            for line in new_sale_order.get('order_line', []):
                domain = False
                if not line[2].get('product_id') and not line[2].get('product_code') and not line[2].get('product_name'):
                    attribute = "product_id/product_code/product_name"
                    message = "Product is Required (not defined correctly in Request Body)"
                    validation_errors.append({
                            "attribute": attribute,
                            "error": "Not found"
                        })
                    break

                elif line[2].get('product_id'):
                    domain = [('id', '=', line[2].get('product_id'))]
                    attribute = 'ID Product'
                    fields = ['id', 'name']
                    message = "Product {info} not Found".format(
                        info=line[2].get('id'))
                elif line[2].get('product_code'):
                    domain = [
                        ('default_code', '=', line[2].get('product_code'))]
                    attribute = 'product_code'
                    fields = ['id', 'name']
                    message = "Product {info} not Found".format(
                        info=line[2].get('product_code'))
                    
                elif line[2].get('product_name'):
                    domain = [('name', '=', line[2].get('product_name'))]
                    attribute = 'product_name'
                    message = "Product {info} not found".format(
                        info=line[2].get('product_name'))
                    fields = ['id', 'name']
                if domain:
                    data = request.env['product.product'].sudo(
                    ).search_read(domain=domain, fields=fields)
                    
                    if data:
                        line[2]['product_id'] = data[0].get('id')
                    else:
                        validation_errors.append({
                        "attribute": attribute,
                        "error": "Not found"
                    })
                        break
                else:
                    validation_errors.append({
                        "attribute": attribute,
                        "error": message
                    })
                    break

                if not line[2].get('product_uom_qty'):
                    validation_errors.append({
                        "attribute": 'quantity',
                        "error": 'Product Quantity is Required (not defined correctly in Request Body)'
                    })
                    break
            

        return validation_errors
    
    def validate_amount_total(self, sale_order_id):
        validation_errors = []
        if sale_order_id.amount_total < 0:
            validation_errors.append({
                "attribute": 'Amount Total',
                "error": 'Wrong credit or debit value in accounting entry !',
                "note": 'But %s already created' % sale_order_id.name
            })
        elif sale_order_id.amount_total == 0:
            validation_errors.append({
                "attribute": 'Amount Total',
                "error": 'You can not register a payment because there is nothing left to pay on the selected journal items.',
                "note": 'But %s already created' % sale_order_id.name
            })
        return validation_errors
    
    def api_post_sale_order_with_available_cust(self, body, **kwargs):
        
        try:            
            new_sale_order = body.get('data', False)
            validation = self.api_validation(new_sale_order)
            if validation:
                return validation
            uid = kwargs.get('uid', 1)
            validation_errors = []
            amount_type = False
            x_reconcile_model_id = new_sale_order.get('x_studio_reconcile_model', False)
            on_the_spot_method_payment = 15
            if new_sale_order:
                domain = [('name', '=', new_sale_order.get('customer_name'))]
                fields = ['id', 'name']
                data = request.env['res.partner'].sudo().search_read(
                    domain=domain, fields=fields)
                if data:
                    new_sale_order['partner_id'] = data[0].get('id')

                new_sale_order.pop('customer_name', None)

                product_uom_qty = 0
                for line in new_sale_order.get('order_line', []):
                    line[2].pop('product_name', None)
                    line[2].pop('product_code', None)
                    product_uom_qty = line[2].get('product_uom_qty')   # order line/item come from website is always 1. that is why we assign it like this

                journal_id_ = 0
                cek_account_journal_in_reconce_model = self.env['account.reconcile.model'].search(
                    [('id', '=', new_sale_order['x_studio_reconcile_model'])])
                for reconce_model in cek_account_journal_in_reconce_model:
                    journal_id_ = reconce_model.x_studio_journal_bank.id

                if 'journal_id' not in new_sale_order:
                    new_sale_order['journal_id'] = journal_id_

                id_so = 0
                time_now = datetime.now()
                current_time = time_now.strftime("%H:%M:%S")
                current_time_object = datetime.strptime(current_time, "%H:%M:%S")
                dateorder_ = new_sale_order.get('date_order') + " " + current_time
                dateorder_datetime_object = datetime.strptime(dateorder_, "%Y-%m-%d %H:%M:%S")
                date_from_api = new_sale_order.get('date_order')
                date_object_from_api = datetime.strptime(date_from_api, "%Y-%m-%d")

                amount_untaxed = 0
                partner_obj = self.env['res.partner'].search([('id', '=', new_sale_order['partner_id'])])
                for order_line in new_sale_order['order_line']:
                    nipt_btd = [2818]
                    if body.get('data').get('order_line')[0][2].get('product_id') in nipt_btd:
                        pricelist_id_dokter = 43
                        new_sale_order['pricelist_id'] = pricelist_id_dokter   # di sini sengaja dipaksa menajdi id segmentasi dokter nipt prime(2818) memang untuk dokter saja. dan saat ini proses pengiriman pricelist id nya masih develoment di agsi dan di web

                    pricelist = self.env['product.pricelist'].browse([new_sale_order['pricelist_id']])
                    for item_id in pricelist.item_ids:
                        product_pricelist_item = self.env['product.pricelist.item'].search([('id', '=', item_id.id),('product_tmpl_id', '=', order_line[2]['product_id'])])
                        for pricelist_item in product_pricelist_item:
                            price_unit = pricelist_item.fixed_price
                            up_dict_price_unit = {'price_unit': price_unit}
                            order_line[2].update(up_dict_price_unit)
                
                
                sale_order_id = self.with_user(uid).create(new_sale_order)
                id_so = sale_order_id.id
                sale_order_id.write({
                    'date_order': new_sale_order.get('date_order')
                })
                price_unit = 0.0
                for so_line in sale_order_id.order_line:
                    product = so_line.product_id.with_context(
                        partner=partner_obj,
                        quantity=product_uom_qty,
                        date=sale_order_id.date_order,
                        pricelist=sale_order_id.pricelist_id.id,
                        uom=so_line.product_uom.id
                    )
                    price_unit = self.env['account.tax']._fix_tax_included_price_company(
                        so_line._get_display_price(product), so_line.product_id.taxes_id, so_line.tax_id, so_line.company_id)

                    amount_untaxed += so_line.price_subtotal
                    sale_order_id.amount_untaxed = amount_untaxed
                    sale_order_id.amount_total = amount_untaxed

                if so_line:
                    for order_line_so in new_sale_order.get('order_line', []):
                        if price_unit == 0.0:
                            print('order_line_so[2]', order_line_so[2])
                            so_line.price_unit = order_line_so[2]['price_unit']
                        else:                            
                            print('price_unit', price_unit)
                            so_line.price_unit = price_unit
                sale_order_id.action_confirm()
                product_aquamarine_ids = [2889,2890,2891,2892,2893,2894,2895,2896,2897,2898,2899,2900,2901,2902,2903,2904]
                nipt = [2818]
                to_revenue_account = product_aquamarine_ids + nipt
                if body.get('data').get('order_line')[0][2].get('product_id') in to_revenue_account :
                    for picking in sale_order_id.picking_ids:
                        for move in picking.move_ids_without_package:
                            for move_line in move.move_line_ids:
                                move_line.qty_done = move.product_uom_qty
                        picking.button_validate()

                    invoice_method = {
                        'advance_payment_method': 'delivered'                        
                    }

                else:
                    invoice_method = {
                        'advance_payment_method': 'percentage',
                        'amount': 100,
                    }

                create_inv = self.env['sale.advance.payment.inv'].with_context(active_model='sale.order',active_ids=sale_order_id.ids).sudo().create(invoice_method)

                if sale_order_id.amount_total < 0:
                    validation_errors.append({
                        "attribute": 'Amount Total',
                        "error": 'Wrong credit or debit value in accounting entry !',
                        "note": 'But %s already created' % sale_order_id.name
                    })
                elif sale_order_id.amount_total == 0:
                    validation_errors.append({
                        "attribute": 'Amount Total',
                        "error": 'You can not register a payment because there is nothing left to pay on the selected journal items.',
                        "note": 'But %s already created' % sale_order_id.name
                    })
                else:
                    create_inv.create_invoices_gsi(product_uom_qty, new_sale_order['journal_id'], date_object_from_api)
                list_of_journal = []

                ### overwrite account of product discount in invoice
                self.assign_account_to_product_discount(sale_order_id)
                
                for invoice in sale_order_id.invoice_ids:
                    inv_date = date_object_from_api
                    invoice.date = inv_date
                    invoice.invoice_date_due = inv_date
                    if invoice.state != 'posted':    # in thise case if the invoice mehtod is 'delivered' it has not posted yet, but if it is precentage (DOWNPAYMENT) it posted in customize code
                        invoice.action_post()

                    
                    inv_date_month_list = inv_date.month
                    inv_date_month_year = inv_date.year
                    count_of_days = calendar.monthrange(inv_date_month_year, inv_date_month_list)
                    date_from = str(inv_date_month_year) + '-' + str(inv_date_month_list) + '-' + '01'
                    date_to = str(inv_date_month_year) + '-' + str(inv_date_month_list) + '-' + str(count_of_days[1])
                    inv_date_month_list_ = str(inv_date_month_list)
                    inv_name = invoice.name
                    list_name_of_bill = self.env['account.move'].search(
                        [])
                    list_of_seq = []
                    list_of_seq_int = []
                    hasil_akhir_list = []
                    hitung_bill = 0
                    seq_number_next = 0
                    if len(inv_date_month_list_) == 1:
                        prefix_name = 'INV' + '/' + str(inv_date_month_year) + '/' + '0' + str(
                            inv_date_month_list) + '/'
                    elif len(inv_date_month_list_) == 2:
                        prefix_name = 'INV' + '/' + str(inv_date_month_year) + '/' + str(inv_date_month_list) + '/'

                    acc_move_obj = self.env['account.move'].search([('sequence_prefix', '=', prefix_name)], limit=1,
                                                                order='sequence_number desc')
                    if acc_move_obj:
                        for acc_move_obj_loop in acc_move_obj:
                            seq_number_next = acc_move_obj_loop.sequence_number
                            list_of_seq.append(str(seq_number_next))

                            list_of_seq.sort()
                            if invoice.date != acc_move_obj.date:
                                for list_of_seq_str in list_of_seq:
                                    if len(list_of_seq_str) == 1:
                                        list_of_seq_0 = int(max(list_of_seq)) + 1
                                        list_of_seq_1 = 000 + list_of_seq_0
                                    else:
                                        list_of_seq_1 = int(max(list_of_seq)) + 1
                            elif invoice.name != acc_move_obj.name:
                                for list_of_seq_str in list_of_seq:
                                    if len(list_of_seq_str) == 1:
                                        list_of_seq_0 = int(max(list_of_seq)) + 1
                                        list_of_seq_1 = 000 + list_of_seq_0
                                    else:
                                        list_of_seq_1 = int(max(list_of_seq)) + 1
                            else:
                                for list_of_seq_str in list_of_seq:
                                    if len(list_of_seq_str) == 1:
                                        list_of_seq_0 = int(max(list_of_seq))
                                        list_of_seq_1 = 000 + list_of_seq_0
                                    else:
                                        list_of_seq_1 = int(max(list_of_seq))

                    else:
                        list_of_seq.append('0000')

                        list_of_seq.sort()
                        if invoice.date != acc_move_obj.date:
                            list_of_seq_1 = int(max(list_of_seq)) + 1
                        else:
                            list_of_seq_1 = int(max(list_of_seq))

                    hasil_inv_name1 = ''
                    zfill_inv_name1 = str(list_of_seq_1)
                    len_of_zfill_inv_name1 = len(zfill_inv_name1)
                    len_of_name = len(max(list_of_seq))
                    kurangi = len_of_name - len_of_zfill_inv_name1
                    hasil_inv_name1 = zfill_inv_name1.zfill(4)
                    self.env.cr.execute(
                        f"""UPDATE account_move SET sequence_number = {int(hasil_inv_name1)} WHERE id = {invoice.id}""")
                    if len(inv_date_month_list_) == 1:
                        str_name = inv_name[0:9] + '0' + inv_date_month_list_ + '/' + hasil_inv_name1
                    elif len(inv_date_month_list_) == 2:
                        str_name = inv_name[0:9] + inv_date_month_list_ + '/' + hasil_inv_name1

                    invoice.name = str_name
                    for so_obj_1 in sale_order_id:
                        if so_obj_1.party_customer != False and so_obj_1.x_studio_agsi_order_id != False:
                            payment_reference_nya = invoice.name + ' - ' + str(so_obj_1.x_studio_agsi_order_id) + ': ' + str(
                                so_obj_1.party_customer)
                        elif so_obj_1.party_customer == False and so_obj_1.x_studio_agsi_order_id != False:
                            payment_reference_nya = invoice.name + ' - ' + str(so_obj_1.x_studio_agsi_order_id)
                        elif so_obj_1.party_customer != False and so_obj_1.x_studio_agsi_order_id == False:
                            payment_reference_nya = invoice.name + ': ' + str(so_obj_1.party_customer)
                        else:
                            payment_reference_nya = invoice.name

                    invoice.write({
                        'payment_reference': payment_reference_nya
                    })

                    for move_line_1 in invoice.line_ids:
                        self.env.cr.execute(
                            f"""UPDATE account_move_line SET name = '{payment_reference_nya}' WHERE id = {move_line_1.id}""")

                    journal = self.env['account.journal'].search([('type', 'in', ['bank', 'cash'])])
                    for journal_obj in journal:
                        list_of_journal.append(journal_obj.id)
                    list_of_journal_awal = list_of_journal[0]
                    if x_reconcile_model_id != on_the_spot_method_payment:
                        if sale_order_id.journal_id == False:
                            for create_inv_obj in create_inv:
                                register_payments = request.env['account.payment.register'].with_context(
                                    active_model='account.move',
                                    active_ids=create_inv.ids).create({
                                    'journal_id': list_of_journal_awal,
                                    'amount': invoice.amount_residual,
                                    'payment_date': date_object_from_api,
                                    'communication': payment_reference_nya,
                                    'group_payment': True,
                                    'payment_method_id': 1,
                                })
                                register_payments.action_create_payments()
                        else:
                            register_payments = request.env['account.payment.register'].with_context(
                                active_model='account.move',
                                active_ids=invoice.ids).create({
                                'journal_id': sale_order_id.journal_id.id,
                                'amount': invoice.amount_residual,
                                'payment_date': date_object_from_api,
                                'communication': payment_reference_nya,
                                'group_payment': True,
                                'payment_method_id': 1,
                            })
                            register_payments.action_create_payments()

                            number_of_invoice_line = 0
                            amount_string = 0
                            amount_string_percentage = 0
                            jr_payment = self.env['account.move'].search([('id', '=', invoice.id+1)])
                            for jr_payment_obj in jr_payment:
                                jr_payment_obj.ref = payment_reference_nya
                                number_of_invoice_line += 1
                                for line_ids_of_jr_payment_obj in jr_payment_obj.line_ids:
                                    reconcile_model_object = self.env['account.reconcile.model'].search(
                                        [('id', '=', new_sale_order['x_studio_reconcile_model'])])
                                    for rc_model in reconcile_model_object:
                                        for rc_model_line in rc_model.line_ids:
                                            amount_type = rc_model_line.amount_type
                                            if not amount_type:
                                                pass
                                            else:
                                                if amount_type == 'fixed':
                                                    amount_string = rc_model_line.amount_string
                                                    account_id = rc_model_line.account_id.id
                                                elif amount_type == 'percentage':
                                                    amount_string_percentage = rc_model_line.amount_string
                                                    account_id = rc_model_line.account_id.id

                                    admin_fee_percentage = (float(amount_string_percentage) / 100) * invoice.amount_total
                                    amount_after_admin_fee_percentage = invoice.amount_total - admin_fee_percentage
                                    if not amount_type and not amount_string_percentage:
                                        pass
                                    else:
                                        if amount_type == 'percentage' and amount_string_percentage != '100':
                                            admin_fee_create = line_ids_of_jr_payment_obj.create({
                                                'account_id': account_id,
                                                'partner_id': data[0].get('id'),
                                                'currency_id': jr_payment_obj.currency_id.id,
                                                'move_id': jr_payment_obj.id,
                                                'debit': line_ids_of_jr_payment_obj.debit - amount_after_admin_fee_percentage,
                                            })
                                            self.env.cr.execute(
                                                f"""UPDATE account_move_line SET partner_id = {data[0].get('id')}, name = '{line_ids_of_jr_payment_obj.name}' WHERE id = {admin_fee_create.id}""")
                                            self.env.cr.execute(
                                                f"""UPDATE account_move SET partner_id = {data[0].get('id')} WHERE id = {admin_fee_create.move_id.id}""")
                                            line_ids_of_jr_payment_obj.write({
                                                'debit': amount_after_admin_fee_percentage
                                            })

                                            if admin_fee_create.debit == 0.0:
                                                self.env.cr.execute(
                                                    f"""DELETE FROM account_move_line WHERE id = {admin_fee_create.id}""")
                                            if len(admin_fee_create) == number_of_invoice_line:
                                                break

                                        elif amount_type == 'fixed':
                                            admin_fee_create = line_ids_of_jr_payment_obj.create({
                                                'account_id': account_id,
                                                'partner_id': data[0].get('id'),
                                                'currency_id': jr_payment_obj.currency_id.id,
                                                'move_id': jr_payment_obj.id,
                                                'debit': float(amount_string),
                                            })

                                            self.env.cr.execute(
                                                f"""UPDATE account_move_line SET partner_id = {data[0].get('id')}, name = '{line_ids_of_jr_payment_obj.name}' WHERE id = {admin_fee_create.id}""")
                                            self.env.cr.execute(
                                                f"""UPDATE account_move SET partner_id = {data[0].get('id')} WHERE id = {admin_fee_create.move_id.id}""")

                                            line_ids_of_jr_payment_obj.write({
                                                'debit': invoice.amount_total - admin_fee_create.debit
                                            })
                                            admin_fee_create.debit = 0.0
                                            if admin_fee_create.debit == 0.0:
                                                self.env.cr.execute(
                                                    f"""DELETE FROM account_move_line WHERE id = {admin_fee_create.id}""")

                                            acc_move_line_fixed = self.env['account.move.line'].search([('move_id', '=', jr_payment_obj.id)])
                                            for acc_move_line_fixed_loop in acc_move_line_fixed:
                                                pass

                                            if len(admin_fee_create) == number_of_invoice_line:
                                                break

                    # self._cr.execute(
                    #     f"""UPDATE account_move SET payment_state = 'in_payment' WHERE id = {invoice.id}""")
                    self.env.cr.execute(
                        f"""UPDATE account_move SET invoice_date = '{date_object_from_api}', date = '{date_object_from_api}' WHERE id = {invoice.id}""")
                    for line_ids_inv in invoice.line_ids:
                        self.env.cr.execute(
                            f"""UPDATE account_move_line SET date = '{date_object_from_api}' WHERE id = {line_ids_inv.id}""")
                
                
                id_of_so_line_2 = []
                for so_line_2 in sale_order_id.order_line:
                    id_of_so_line_2.append(so_line_2.id)
                dp_price = 0
                so_line_obj = self.env['sale.order.line'].search([('id', 'in', id_of_so_line_2), ('name', 'not ilike', 'Down Payment')])
                for so_line_object in so_line_obj:
                    dp_price += so_line_object.price_unit

                so_line_obj_ilike_dp = self.env['sale.order.line'].search(
                    [('id', 'in', id_of_so_line_2), ('name', 'ilike', 'Down Payment')])
                for so_line_object_ilike_dp in so_line_obj_ilike_dp:
                    so_line_object_ilike_dp.price_unit = dp_price

                dateorder_in_view = dateorder_datetime_object + timedelta(hours=7)
                dateorder_in_view_string = dateorder_in_view.strftime("%Y-%m-%d")
                dateorder_in_view_date = datetime.strptime(dateorder_in_view_string, "%Y-%m-%d")
                dateorder_in_view_date_from_api = datetime.strptime(new_sale_order.get('date_order'), "%Y-%m-%d")
                dateorder_in_view_date_real = dateorder_in_view_date - dateorder_in_view_date_from_api

                if dateorder_in_view_date_real.days != 0:
                    dateorder_datetime_object_real = dateorder_datetime_object - timedelta(
                        days=dateorder_in_view_date_real.days)
                    self.env.cr.execute(
                        f"""UPDATE sale_order SET date_order = '{dateorder_datetime_object_real}' WHERE id = {id_so}""")
                else:
                    self.env.cr.execute(
                        f"""UPDATE sale_order SET date_order = '{dateorder_datetime_object}' WHERE id = {id_so}""")
                self.env.cr.commit()
                

                return {
                    "order_number": sale_order_id.name,
                    "status_order": sale_order_id.state,
                    "invoice_status": sale_order_id.invoice_status
                }
        except Exception as err:
            _logger.info("body request /api/v1/post/sale-order exception model :")
            _logger.info(err)
            exc_type, exc_obj, exc_tb = sys.exc_info()
            fname = os.path.split(exc_tb.tb_frame.f_code.co_filename)[1]
            _logger.info("error request sale-order : ")
            _logger.info(exc_tb.tb_lineno)
            print ('completeddddd', exc_tb.tb_frame.f_code)
            return {"err" : str(err)}

    def api_post_sale_order(self, create_cust, body, **kwargs):
        try:
            new_sale_order = body.get('data', False)
            validation = self.api_validation(new_sale_order)            
            if validation:
                return validation
            new_sale_order['partner_id'] = create_cust.id
            uid = kwargs.get('uid', 1)
            validation_errors = []
            amount_type = False
            if new_sale_order:
                domain = [('name', '=', new_sale_order.get('customer_name'))]
                fields = ['id', 'name']
                data = request.env['res.partner'].sudo().search_read(
                    domain=domain, fields=fields)
                if data:
                    new_sale_order['partner_id'] = data[0].get('id')

                new_sale_order.pop('customer_name', None)
                product_uom_qty = 0
                
                for line in new_sale_order.get('order_line', []):
                    line[2].pop('product_name', None)
                    line[2].pop('product_code', None)
                    product_uom_qty = line[2].get('product_uom_qty')

                journal_id_ = 0
                cek_account_journal_in_reconce_model = self.env['account.reconcile.model'].search(
                    [('id', '=', new_sale_order['x_studio_reconcile_model'])])
                for reconce_model in cek_account_journal_in_reconce_model:
                    journal_id_ = reconce_model.x_studio_journal_bank.id

                if 'journal_id' not in new_sale_order:
                    new_sale_order['journal_id'] = journal_id_

                id_so = 0
                sale_order_id = None
                time_now = datetime.now()
                current_time = time_now.strftime("%H:%M:%S")
                current_time_object = datetime.strptime(current_time, "%H:%M:%S")
                dateorder_ = new_sale_order.get('date_order') + " " + current_time
                dateorder_datetime_object = datetime.strptime(dateorder_, "%Y-%m-%d %H:%M:%S")
                date_from_api = new_sale_order.get('date_order')
                date_object_from_api = datetime.strptime(date_from_api, "%Y-%m-%d")

                sale_order_id = None
                amount_untaxed = 0
                partner_obj = self.env['res.partner'].search([('id', '=', new_sale_order['partner_id'])])
                for order_line in new_sale_order['order_line']:
                    nipt_btd = [2818]
                    if body.get('data').get('order_line')[0][2].get('product_id') in nipt_btd:
                        pricelist_id_dokter = 43
                        new_sale_order['pricelist_id'] = pricelist_id_dokter   # di sini sengaja dipaksa menajdi id segmentasi dokter nipt prime(2818) memang untuk dokter saja. dan saat ini proses pengiriman pricelist id nya masih develoment di agsi dan di web
                    pricelist = self.env['product.pricelist'].browse([new_sale_order['pricelist_id']])
                    for item_id in pricelist.item_ids:
                        product_pricelist_item = self.env['product.pricelist.item'].search([('id', '=', item_id.id),('product_tmpl_id', '=', order_line[2]['product_id'])])
                        for pricelist_item in product_pricelist_item:
                            price_unit = pricelist_item.fixed_price
                            up_dict_price_unit = {'price_unit': price_unit}
                            order_line[2].update(up_dict_price_unit)
                
                sale_order_id = self.with_user(uid).create(new_sale_order)
                id_so = sale_order_id.id
                sale_order_id.write({
                    'date_order': new_sale_order.get('date_order')
                })
                price_unit = 0.0
                for so_line in sale_order_id.order_line:
                    product = so_line.product_id.with_context(
                        partner=partner_obj,
                        quantity=product_uom_qty,
                        date=sale_order_id.date_order,
                        pricelist=sale_order_id.pricelist_id.id,
                        uom=so_line.product_uom.id
                    )
                    price_unit = self.env['account.tax']._fix_tax_included_price_company(
                        so_line._get_display_price(product), so_line.product_id.taxes_id, so_line.tax_id,
                        so_line.company_id)

                    amount_untaxed += so_line.price_subtotal
                    sale_order_id.amount_untaxed = amount_untaxed
                    sale_order_id.amount_total = amount_untaxed

                if so_line:
                    for order_line_so in new_sale_order.get('order_line', []):
                        if price_unit == 0.0:
                            print('order_line_so[2]', order_line_so[2])
                            so_line.price_unit = order_line_so[2]['price_unit']
                        else:                            
                            print('price_unit', price_unit)
                            so_line.price_unit = price_unit
                sale_order_id.action_confirm()
                product_aquamarine_ids = [2889,2890,2891,2892,2893,2894,2895,2896,2897,2898,2899,2900,2901,2902,2903,2904]
                nipt = [2818]
                to_revenue_account = product_aquamarine_ids + nipt
                if body.get('data').get('order_line')[0][2].get('product_id') in to_revenue_account:
                    for picking in sale_order_id.picking_ids:
                        for move in picking.move_ids_without_package:
                            for move_line in move.move_line_ids:
                                move_line.qty_done = move.product_uom_qty
                        picking.button_validate()

                    invoice_method = {
                        'advance_payment_method': 'delivered'                        
                    }

                else:
                    invoice_method = {
                        'advance_payment_method': 'percentage',
                        'amount': 100,
                    }

                
                create_inv = self.env['sale.advance.payment.inv'].with_context(active_model='sale.order',
                                                                            active_ids=sale_order_id.ids).sudo().create(invoice_method)

                if sale_order_id.amount_total < 0:
                    validation_errors.append({
                        "attribute": 'Amount Total',
                        "error": 'Wrong credit or debit value in accounting entry !',
                        "note": 'But %s already created' % sale_order_id.name
                    })
                elif sale_order_id.amount_total == 0:
                    validation_errors.append({
                        "attribute": 'Amount Total',
                        "error": 'You can not register a payment because there is nothing left to pay on the selected journal items.',
                        "note": 'But %s already created' % sale_order_id.name
                    })
                else:
                    create_inv.create_invoices_gsi(product_uom_qty, new_sale_order['journal_id'], date_object_from_api)
                list_of_journal = []
                
                ### overwrite account of product discount in invoice
                self.assign_account_to_product_discount(sale_order_id)

                for invoice in sale_order_id.invoice_ids:
                    inv_date = date_object_from_api
                    invoice.date = inv_date
                    invoice.invoice_date_due = inv_date
                    inv_date_month_list = inv_date.month
                    inv_date_month_year = inv_date.year
                    if invoice.state != 'posted':    # in thise case if the invoice mehtod is 'delivered' it has not posted yet, but if it is precentage (DOWNPAYMENT) it posted in customize code
                        invoice.action_post()
                    count_of_days = calendar.monthrange(inv_date_month_year, inv_date_month_list)
                    date_from = str(inv_date_month_year) + '-' + str(inv_date_month_list) + '-' + '01'
                    date_to = str(inv_date_month_year) + '-' + str(inv_date_month_list) + '-' + str(count_of_days[1])
                    inv_date_month_list_ = str(inv_date_month_list)
                    inv_name = invoice.name
                    list_name_of_bill = self.env['account.move'].search(
                        [])
                    list_of_seq = []
                    list_of_seq_int = []
                    hasil_akhir_list = []
                    hitung_bill = 0
                    seq_number_next = 0
                    if len(inv_date_month_list_) == 1:
                        prefix_name = 'INV' + '/' + str(inv_date_month_year) + '/' + '0' + str(
                            inv_date_month_list) + '/'
                    elif len(inv_date_month_list_) == 2:
                        prefix_name = 'INV' + '/' + str(inv_date_month_year) + '/' + str(inv_date_month_list) + '/'

                    acc_move_obj = self.env['account.move'].search([('sequence_prefix', '=', prefix_name)], limit=1,
                                                                order='sequence_number desc')
                    if acc_move_obj:
                        for acc_move_obj_loop in acc_move_obj:
                            seq_number_next = acc_move_obj_loop.sequence_number
                            list_of_seq.append(str(seq_number_next))

                            list_of_seq.sort()
                            if invoice.date != acc_move_obj.date:
                                for list_of_seq_str in list_of_seq:
                                    if len(list_of_seq_str) == 1:
                                        list_of_seq_0 = int(max(list_of_seq)) + 1
                                        list_of_seq_1 = 000 + list_of_seq_0
                                    else:
                                        list_of_seq_1 = int(max(list_of_seq)) + 1
                            elif invoice.name != acc_move_obj.name:
                                for list_of_seq_str in list_of_seq:
                                    if len(list_of_seq_str) == 1:
                                        list_of_seq_0 = int(max(list_of_seq)) + 1
                                        list_of_seq_1 = 000 + list_of_seq_0
                                    else:
                                        list_of_seq_1 = int(max(list_of_seq)) + 1
                            else:
                                for list_of_seq_str in list_of_seq:
                                    if len(list_of_seq_str) == 1:
                                        list_of_seq_0 = int(max(list_of_seq))
                                        list_of_seq_1 = 000 + list_of_seq_0
                                    else:
                                        list_of_seq_1 = int(max(list_of_seq))

                    else:
                        list_of_seq.append('0000')

                        list_of_seq.sort()
                        if invoice.date != acc_move_obj.date:
                            list_of_seq_1 = int(max(list_of_seq)) + 1
                        else:
                            list_of_seq_1 = int(max(list_of_seq))

                    hasil_inv_name1 = ''
                    zfill_inv_name1 = str(list_of_seq_1)
                    len_of_zfill_inv_name1 = len(zfill_inv_name1)
                    len_of_name = len(max(list_of_seq))
                    kurangi = len_of_name - len_of_zfill_inv_name1
                    hasil_inv_name1 = zfill_inv_name1.zfill(4)
                    self.env.cr.execute(
                        f"""UPDATE account_move SET sequence_number = {int(hasil_inv_name1)} WHERE id = {invoice.id}""")
                    if len(inv_date_month_list_) == 1:
                        str_name = inv_name[0:9] + '0' + inv_date_month_list_ + '/' + hasil_inv_name1
                    elif len(inv_date_month_list_) == 2:
                        str_name = inv_name[0:9] + inv_date_month_list_ + '/' + hasil_inv_name1

                    invoice.name = str_name
                    for so_obj_1 in sale_order_id:
                        if so_obj_1.party_customer != False and so_obj_1.x_studio_agsi_order_id != False:
                            payment_reference_nya = invoice.name + ' - ' + str(
                                so_obj_1.x_studio_agsi_order_id) + ': ' + str(
                                so_obj_1.party_customer)
                        elif so_obj_1.party_customer == False and so_obj_1.x_studio_agsi_order_id != False:
                            payment_reference_nya = invoice.name + ' - ' + str(so_obj_1.x_studio_agsi_order_id)
                        elif so_obj_1.party_customer != False and so_obj_1.x_studio_agsi_order_id == False:
                            payment_reference_nya = invoice.name + ': ' + str(so_obj_1.party_customer)
                        else:
                            payment_reference_nya = invoice.name

                    invoice.write({
                        'payment_reference': payment_reference_nya
                    })

                    for move_line_1 in invoice.line_ids:
                        self.env.cr.execute(
                            f"""UPDATE account_move_line SET name = '{payment_reference_nya}' WHERE id = {move_line_1.id}""")

                    journal = self.env['account.journal'].search([('type', 'in', ['bank', 'cash'])])
                    for journal_obj in journal:
                        list_of_journal.append(journal_obj.id)
                    list_of_journal_awal = list_of_journal[0]
                    if sale_order_id.journal_id == False:
                        for create_inv_obj in create_inv:
                            register_payments = request.env['account.payment.register'].with_context(
                                active_model='account.move',
                                active_ids=create_inv.ids).create({
                                'journal_id': list_of_journal_awal,
                                'amount': invoice.amount_residual,
                                'payment_date': date_object_from_api,
                                'communication': payment_reference_nya,
                                'group_payment': True,
                                'payment_method_id': 1,
                            })
                            register_payments.action_create_payments()
                    else:
                        register_payments = request.env['account.payment.register'].with_context(
                            active_model='account.move',
                            active_ids=invoice.ids).create({
                            'journal_id': sale_order_id.journal_id.id,
                            'amount': invoice.amount_residual,
                            'payment_date': date_object_from_api,
                            'communication': payment_reference_nya,
                            'group_payment': True,
                            'payment_method_id': 1,
                        })
                        register_payments.action_create_payments()

                        number_of_invoice_line = 0
                        amount_string = 0
                        amount_string_percentage = 0
                        jr_payment = self.env['account.move'].search([('id', '=', invoice.id + 1)])
                        for jr_payment_obj in jr_payment:
                            jr_payment_obj.ref = payment_reference_nya
                            number_of_invoice_line += 1
                            for line_ids_of_jr_payment_obj in jr_payment_obj.line_ids:
                                reconcile_model_object = self.env['account.reconcile.model'].search(
                                    [('id', '=', new_sale_order['x_studio_reconcile_model'])])
                                for rc_model in reconcile_model_object:
                                    for rc_model_line in rc_model.line_ids:
                                        amount_type = rc_model_line.amount_type
                                        if not amount_type:
                                            pass
                                        else:
                                            if amount_type == 'fixed':
                                                amount_string = rc_model_line.amount_string
                                                account_id = rc_model_line.account_id.id
                                            elif amount_type == 'percentage':
                                                amount_string_percentage = rc_model_line.amount_string
                                                account_id = rc_model_line.account_id.id

                                admin_fee_percentage = (float(amount_string_percentage) / 100) * invoice.amount_total
                                amount_after_admin_fee_percentage = invoice.amount_total - admin_fee_percentage
                                if not amount_type and not amount_string_percentage:
                                    pass
                                else:
                                    if amount_type == 'percentage' and amount_string_percentage != '100':
                                        admin_fee_create = line_ids_of_jr_payment_obj.create({
                                            'account_id': account_id,
                                            'partner_id': data[0].get('id'),
                                            'currency_id': jr_payment_obj.currency_id.id,
                                            'move_id': jr_payment_obj.id,
                                            'debit': line_ids_of_jr_payment_obj.debit - amount_after_admin_fee_percentage,
                                        })
                                        self.env.cr.execute(
                                            f"""UPDATE account_move_line SET partner_id = {data[0].get('id')}, name = '{line_ids_of_jr_payment_obj.name}' WHERE id = {admin_fee_create.id}""")
                                        self.env.cr.execute(
                                            f"""UPDATE account_move SET partner_id = {data[0].get('id')} WHERE id = {admin_fee_create.move_id.id}""")
                                        line_ids_of_jr_payment_obj.write({
                                            'debit': amount_after_admin_fee_percentage
                                        })

                                        if admin_fee_create.debit == 0.0:
                                            self.env.cr.execute(
                                                f"""DELETE FROM account_move_line WHERE id = {admin_fee_create.id}""")
                                        if len(admin_fee_create) == number_of_invoice_line:
                                            break

                                    elif amount_type == 'fixed':
                                        admin_fee_create = line_ids_of_jr_payment_obj.create({
                                            'account_id': account_id,
                                            'partner_id': data[0].get('id'),
                                            'currency_id': jr_payment_obj.currency_id.id,
                                            'move_id': jr_payment_obj.id,
                                            'debit': float(amount_string),
                                        })

                                        self.env.cr.execute(
                                            f"""UPDATE account_move_line SET partner_id = {data[0].get('id')}, name = '{line_ids_of_jr_payment_obj.name}' WHERE id = {admin_fee_create.id}""")
                                        self.env.cr.execute(
                                            f"""UPDATE account_move SET partner_id = {data[0].get('id')} WHERE id = {admin_fee_create.move_id.id}""")

                                        line_ids_of_jr_payment_obj.write({
                                            'debit': invoice.amount_total - admin_fee_create.debit
                                        })
                                        admin_fee_create.debit = 0.0
                                        if admin_fee_create.debit == 0.0:
                                            self.env.cr.execute(
                                                f"""DELETE FROM account_move_line WHERE id = {admin_fee_create.id}""")

                                        acc_move_line_fixed = self.env['account.move.line'].search(
                                            [('move_id', '=', jr_payment_obj.id)])
                                        for acc_move_line_fixed_loop in acc_move_line_fixed:
                                            pass

                                        if len(admin_fee_create) == number_of_invoice_line:
                                            break

                    # self._cr.execute(
                    #     f"""UPDATE account_move SET payment_state = 'in_payment' WHERE id = {invoice.id}""")
                    self.env.cr.execute(
                        f"""UPDATE account_move SET invoice_date = '{date_object_from_api}', date = '{date_object_from_api}' WHERE id = {invoice.id}""")
                    for line_ids_inv in invoice.line_ids:
                        self.env.cr.execute(
                            f"""UPDATE account_move_line SET date = '{date_object_from_api}' WHERE id = {line_ids_inv.id}""")

                id_of_so_line_2 = []
                for so_line_2 in sale_order_id.order_line:
                    id_of_so_line_2.append(so_line_2.id)
                dp_price = 0
                so_line_obj = self.env['sale.order.line'].search(
                    [('id', 'in', id_of_so_line_2), ('name', 'not ilike', 'Down Payment')])
                for so_line_object in so_line_obj:
                    dp_price += so_line_object.price_unit

                so_line_obj_ilike_dp = self.env['sale.order.line'].search(
                    [('id', 'in', id_of_so_line_2), ('name', 'ilike', 'Down Payment')])
                for so_line_object_ilike_dp in so_line_obj_ilike_dp:
                    so_line_object_ilike_dp.price_unit = dp_price

                dateorder_in_view = dateorder_datetime_object + timedelta(hours=7)
                dateorder_in_view_string = dateorder_in_view.strftime("%Y-%m-%d")
                dateorder_in_view_date = datetime.strptime(dateorder_in_view_string, "%Y-%m-%d")
                dateorder_in_view_date_from_api = datetime.strptime(new_sale_order.get('date_order'), "%Y-%m-%d")
                dateorder_in_view_date_real = dateorder_in_view_date - dateorder_in_view_date_from_api

                if dateorder_in_view_date_real.days != 0:
                    dateorder_datetime_object_real = dateorder_datetime_object - timedelta(
                        days=dateorder_in_view_date_real.days)
                    self.env.cr.execute(
                        f"""UPDATE sale_order SET date_order = '{dateorder_datetime_object_real}' WHERE id = {id_so}""")
                else:
                    self.env.cr.execute(
                        f"""UPDATE sale_order SET date_order = '{dateorder_datetime_object}' WHERE id = {id_so}""")
                self.env.cr.commit()
                if validation_errors:
                    return {'error': {'code': 401, 'message': validation_errors, }}

                return {
                    "order_number": sale_order_id.name,
                    "status_order": sale_order_id.state,
                    "invoice_status": sale_order_id.invoice_status
                }
        except Exception as err:
            print ('body request /api/v1/post/sale-order model : ', err)
            exc_type, exc_obj, exc_tb = sys.exc_info()
            fname = os.path.split(exc_tb.tb_frame.f_code.co_filename)[1]
            print('error request sale-order exception model: ', exc_type, fname, exc_tb.tb_lineno)
            _logger.info("errrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrr")
            _logger.info(exc_tb.tb_lineno)
            return {"err" : str(err)}

    # @staticmethod
    def send_email_to_user(self):

        try:
            smtp_obj = self.env['ir.mail_server']
            smtp_obj_active = smtp_obj.search([('active', '=', True)])
            
            if smtp_obj_active:
                mail_pool = self.env['mail.mail']

                values = {}

                base_url = request.env['ir.config_parameter'].get_param('web.base.url')
                base_url += '/web#id=%d&view_type=form&model=%s' % (self.id, self._name)

                body_email = """
                                    <a href=%s>%s</a> has been confirmed.<br><br>
                                    Thank you.<br><br>
                                    GSI Admin
                                """ % (base_url, self.name)

                subject_email = 'Quotation %s has been confirmed test' % self.name

                values.update({'subject': subject_email})
                values.update({'email_from': 'No-Reply@gsilab.id'})
                values.update({'email_to': 'desta.andriyani@gsilab.id'})
                values.update({'email_cc': 'Harrimen.Rein@gsilab.id'})
                values.update({'body_html': body_email})
                values.update({
                    'res_id': self.id})  # [optional] here is the record id, where you want to post that email after sending
                values.update({
                    'model': 'sale.order'})  # [optional] here is the object(like 'project.project')  to whose record id you want to post that email after sending
                msg_id = mail_pool.create(values)

                if msg_id:
                    mail_sent = msg_id.send()
                    _logger.info("mail has been sent")
                    _logger.info(mail_sent)
                    return mail_sent
            else:
                return False
            
        except Exception as err:
            _logger.info("Error when try to send email")
            _logger.info(err)
            return False
    
    def send_email_to_approver(self):
        try:
            smtp_obj = self.env['ir.mail_server']
            smtp_obj_active = smtp_obj.search([('active', '=', True)])
            
            if smtp_obj_active:
                mail_pool = self.env['mail.mail']

                values = {}

                base_url = request.env['ir.config_parameter'].get_param('web.base.url')
                base_url += '/web#id=%d&view_type=form&model=%s' % (self.id, self._name)

                body_email = """
                                    <a href=%s>%s</a> has been created, Please approve.<br><br>
                                    Thank you.<br><br>
                                    GSI Admin
                                """ % (base_url, self.name)

                subject_email = 'Quotation %s has been created ' % self.name

                values.update({'subject': subject_email})
                values.update({'email_from': 'No-Reply@gsilab.id'})
                values.update({'email_to': 'ephi.marbun@genomika.id'})
                values.update({'body_html': body_email})
                values.update({
                    'res_id': self.id}) 
                values.update({
                    'model': 'sale.order'})
                msg_id = mail_pool.create(values)

                if msg_id:
                    mail_sent = msg_id.send()
                    _logger.info("mail has been sent")
                    _logger.info(mail_sent)
                    return mail_sent
                
            else:
                return False
                
        except Exception as err:
            _logger.info("Error when try to send email")
            _logger.info(err)
            return False

    
    def prepare_value_purchase_request(self):
        user = self.env.user
        emp_obj = self.env['hr.employee']
        requestor_id_desta = 15
        # department = emp_obj.search([('user_id', '=', user.id)]).department_id
        department = emp_obj.browse(requestor_id_desta).department_id
        
        
        vals = {
            'partner_id' : 8516,
            'date_order' : datetime.today(),
            'requestor' : requestor_id_desta,
            'purchase_request_type' : 11,
            'department' : department.id,
            'user_id' :user.id,
            'currency_id' : user.company_id.currency_id.id,
            'line_ids' : [],
            'description' : self.name
        }

        return vals


    def create_pr(self):
        purchase_request_obj = self.env['purchase.request']
        pr_vals_list = []
        for order in self:
            pr_vals = order.prepare_value_purchase_request()
            pr_lines = []
            for line in self.order_line:
                prepared_line = line.prepare_values_purchase_request_line()
                pr_lines.append(prepared_line)

            pr_vals['line_ids'] = [(0, 0, pr_line_id) for pr_line_id in pr_lines]

        pr_vals_list.append(pr_vals)

        pr_id = purchase_request_obj.create(pr_vals_list)
        return pr_id
   
    def action_confirm(self):
        agsi_user_id = 27    
          
        if self.env.user.login == 'ontserviceprovider@gsilab.id':            
            self.request_approval()
            self.send_email_to_approver()
            
        else:    
            res = super(SaleOrder, self).action_confirm()
                    
            for order in self:
                if order.create_uid.id != agsi_user_id:
                    self.send_email_to_user()

            return res
    
    def request_approval(self):
        self.write({'state': 'first_approval'})
        
    def approve(self):

        res = super(SaleOrder, self).action_confirm()
        if res:
            self.create_pr()
            for order in self:
                self.send_email_to_user()
                
    def reject_quotation(self):
        self.write({'state': 'reject'})



    
    
class sale_order_line(models.Model):
    _inherit = 'sale.order.line'

    def prepare_values_purchase_request_line(self):
        
        vals = {
            'product_id' : self.product_id.id,
            'name' : self.product_id.name,
            'expected_price' : 5,  # this value will be edited in PO by mba afril
            'product_qty' : self.product_uom_qty,
            'product_uom' : self.product_uom.id,
            'purchase_order_line_state' : 'draft'
        }
        
        return vals


class api_queue(models.Model):
    _name = "api.queue"
    _description = "Table for API Payload Queue"

    payload = fields.Text('Payload')
    order_id = fields.Text('aGSI Order ID')
    payload_status = fields.Char('Payload Status')
    transaction_status = fields.Boolean('Transaction Status')