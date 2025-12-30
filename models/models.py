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
        ('CLINIC', 'CLINIC'),
    ], string='Order Type')
    
    state = fields.Selection(
        selection_add=[('first_approval', 'Waiting 1st Approval'),('reject', 'Reject')],
    )
    
    is_approver = fields.Boolean(compute="_get_approver")
    delivery_service_type = fields.Selection([('Walkin', 'WalkIn'), ('HS', 'Home Service Tanpa Ongkir'), ('HSJak', 'Home Service Dengan Ongkir Jakarta + 100k'), ('HSLuar', 'Home Service Dengan Ongkir Luar Jakarta + 200k')], string="Delivery Service Type")    
    has_invoiced = fields.Boolean(string='Invoiced', compute='_compute_has_invoiced', store=True)

    @api.depends('invoice_ids')
    def _compute_has_invoiced(self):
        for order in self:
            order.has_invoiced = bool(order.invoice_ids)

    
    
        
    def cancel_and_duplicate_order(self):
        return
        order_ids = [1]
        product_ids_to_exclude = [671]  # Ganti dengan ID product yang ingin dihapus

        orders = self.env['sale.order'].browse(order_ids)
        
        for order in orders:
            
            # 1. Ambil semua data order (termasuk order_line)
            order_data = order.copy_data()[0]

            # 2. Filter order_line agar tidak termasuk product yang dikecualikan
            filtered_lines = []
            for line in order_data.get('order_line', []):
                product_id = line[2].get('product_id')
                if product_id not in product_ids_to_exclude:
                    filtered_lines.append(line)
            
            # 3. Ganti order_line dengan yang sudah difilter
            order_data['order_line'] = filtered_lines

            # 4. Buat duplikat order dengan line yang sudah disaring
            new_order = self.env['sale.order'].create(order_data)
            new_order.action_confirm()

            # 5. Cancel order asli
            order.action_cancel()

            _logger.info(f"Copied {order.name} -> {new_order.name} (tanpa produk {product_ids_to_exclude})")

        return True
    
    def _prepare_confirmation_values(self):
        # _logger.info("**** _prepare_confirmation_values")
        result = super(SaleOrder, self)._prepare_confirmation_values()
        user_obj = self.env['res.users']
        user = user_obj.browse(self.env.uid)
        
        if user.login == 'webClinic' or user.login == 'No-Reply@gsilab.id':
            result = {
            'state': 'sale',
        }
        return result
    
    @api.depends('order_line.price_total')
    def _amount_all(self):
        """
        Compute the total amounts of the SO.
        """
        if len(self) == 1 and self.order_type == 'WEB':        
            ppn_amount = [line.tax_id.amount for line in self.order_line if line.tax_id]
            
            prod_categ_aquamarine_id = 96
                        
            for order in self:
                amount_untaxed = amount_tax = 0.0
                is_aquamarine = False
                for line in order.order_line:
                    amount_untaxed += line.price_subtotal
                    amount_tax += line.price_tax
                    if line.product_id.categ_id.id == prod_categ_aquamarine_id:
                        if not is_aquamarine:
                            is_aquamarine = True
                if ppn_amount and is_aquamarine:
                    amount_tax = (amount_untaxed * ppn_amount[0]) / 100
                order.update({
                    'amount_untaxed': amount_untaxed,
                    'amount_tax': amount_tax,
                    'amount_total': amount_untaxed + amount_tax,
                })
        else:
            super(SaleOrder, self)._amount_all()

    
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

    def action_cancel_data_clinic(self):
        return
        order_obj = self.env['sale.order']
        start_date = datetime.strptime('2025-06-01', '%Y-%m-%d')
        end_date = datetime.strptime('2025-06-28', '%Y-%m-%d')  # Hari berikutnya
        

        order_to_delete_ids = order_obj.search([
            ('order_type', '=', 'CLINIC'),
            ('create_date', '>=', start_date),
            ('create_date', '<=', end_date),
            ('invoice_status', '!=', 'to invoice'),
            ('id', '=', )
        ])
        
        
        if len(order_to_delete_ids) == 165:
            for order in order_to_delete_ids:
                order.state = 'cancel'
        
        

    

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
        
        order_line = data_dict.get('order_line').copy()
        patients = data_dict.get('patient').copy()
        number_of_line = len(order_line)
        number_of_patients = len(patients)
        product_discount = 671
        prod_categ_aquamarine_id = 96
        
        product_template_obj = self.env['product.template']
        product_obj = self.env['product.product']
        prod_aquamarine_record_ids = product_template_obj.search([('categ_id', '=', prod_categ_aquamarine_id)])
        product_aquamarine_ids = [prod.id for prod in prod_aquamarine_record_ids]
        tax_12_sale = 28
        
        for index, line in enumerate(order_line):            
            
            if line[2].get('product_id') == product_discount: 
                order_line.pop(index)
             
        vals = {
            'product_id' : '',
            'booking_id' : '',
            'patient_name' : '',
            'refferal_booking_id' : '',
            'product_uom_qty': 1,  # karena setiap patient sudah dipisah linenya, maka qty nya pasti selalu 1
            'price_unit': 0

        }
        if number_of_patients == 1:
            last_vals = []
            product = product_obj.search([('product_tmpl_id', '=', line[2].get('product_id'))])
            
            for line in order_line:
                vals['product_id'] = product.id
                self.add_tax(line, product_aquamarine_ids, tax_12_sale, vals, data_dict)

            for patient in patients:                
                vals['booking_id'] = patient[2].get('booking_id')
                vals['patient_name'] = patient[2].get('patient_name')
                vals['refferal_booking_id'] = patient[2].get('refferal_booking_id')
            last_vals.append([0,0, vals])
        
        elif number_of_patients > 1:
            last_vals = []
            for line in order_line:                
                product = product_obj.search([('product_tmpl_id', '=', line[2].get('product_id'))])
                patient_pop = patients[:line[2].get('product_uom_qty')]
                
                for patient in patient_pop:      
                    # vals = {}       
                    vals_in = {
                        'product_id' : '',
                        'booking_id' : '',
                        'patient_name' : '',
                        'product_uom_qty': 1,  # karena setiap patient sudah dipisah linenya, maka qty nya pasti selalu 1
                        'price_unit': 0

                    }
                    vals_in['product_id'] = product.id
                    vals_in['booking_id'] = patient[2].get('booking_id')
                    vals_in['patient_name'] = patient[2].get('patient_name')
                    vals_in['refferal_booking_id'] = patient[2].get('refferal_booking_id')
                    self.add_tax(line, product_aquamarine_ids, tax_12_sale, vals_in, data_dict)
                    last_vals.append((0,0,vals_in))
                if patient_pop:
                    del patients[:line[2].get('product_uom_qty')]

        return last_vals
    
    def add_tax(self, line, prod_ids, ppn, vals, data_dict):
        """
            ADD tax to order line
            PENTING : untuk saat ini, tax conflict dengan pakai advance receipt. perlu diinvestigasi.
            param : 
                product_ids : depend to the product_categories. currently this category is only for aquamrine category
        """        
        print('add tax ..............')     
        partners_no_tax = ['AGSI-PRT034185']
        customer_code_ref = data_dict.get('customer_code_ref', '')   
        if customer_code_ref not in  partners_no_tax:
            if line[2].get('product_id') in prod_ids:
                vals['tax_id'] = [(6, 0, [ppn])]
            
    
    def detail_line_web(self, data_dict):        
        order_line = data_dict.get('order_line').copy()
        patients = data_dict.get('patient').copy()
        number_of_line = len(order_line)
        number_of_patients = len(patients)
        product_discount = 671
        prod_categ_aquamarine_id = 96
        discount_line = []
        product_template_obj = self.env['product.template']
        product_obj = self.env['product.product']
        prod_aquamarine_record_ids = product_template_obj.search([('categ_id', '=', prod_categ_aquamarine_id)])
        product_aquamarine_ids = [prod.id for prod in prod_aquamarine_record_ids]

        
        tax_12_sale = 28
        
        for index, line in enumerate(order_line):
            if line[2].get('product_id') == product_discount: 
                discount_line = order_line.pop(index)
            else:
                product = product_obj.search([('product_tmpl_id', '=', line[2].get('product_id'))])
             
        vals = {
            'product_id' : '',
            'booking_id' : '',
            'patient_name' : '',
            'refferal_booking_id' : '',
            'product_uom_qty': 1,  # karena setiap patient sudah dipisah linenya, maka qty nya pasti selalu 1
            'price_unit': 0,
            'tax_id' : []

        }
        if number_of_patients == 1:
            last_vals = []
            for line in order_line:
                vals['product_id'] = product.id
                
                if line[2].get('product_id') in product_aquamarine_ids:
                    vals['tax_id'] = [(6, 0, [tax_12_sale])]

            for patient in patients:                
                vals['booking_id'] = patient[2].get('booking_id')
                vals['patient_name'] = patient[2].get('patient_name')
                vals['refferal_booking_id'] = patient[2].get('refferal_booking_id')
            last_vals.append([0,0, vals])
        
        elif number_of_patients > 1:
            last_vals = []
            for line in order_line:                
                patient_pop = patients[:line[2].get('product_uom_qty')]
                
                for patient in patient_pop:                          
                    vals_in = {
                        'product_id' : '',
                        'booking_id' : '',
                        'patient_name' : '',
                        'refferal_booking_id' : '',
                        'product_uom_qty': 1,  # karena setiap patient sudah dipisah linenya, maka qty nya pasti selalu 1
                        'price_unit': 0,
                        'tax_id': []
                    }
                    
                    vals_in['product_id'] = product.id
                    vals_in['booking_id'] = patient[2].get('booking_id')
                    vals_in['patient_name'] = patient[2].get('patient_name')    
                    vals_in['refferal_booking_id'] = patient[2].get('refferal_booking_id')   
                    
                    #################
                    ### disini tetap pakai id asli dari body request api (line[2].get('product_id')), itu benar karena memang itu adalah untuk produc template dan di product template yg ditentukan kategoryinya
                    ################# 
                    if line[2].get('product_id') in product_aquamarine_ids:
                        vals_in['tax_id'] = [(6, 0, [tax_12_sale])]
                
                    last_vals.append((0,0,vals_in))
                
                if patient_pop:
                    del patients[:line[2].get('product_uom_qty')]
        
        if discount_line:
            last_vals.append(discount_line)
        
        return last_vals
    
    
    def prepare_quotation(self, body):
        new_sale_order = {
            'partner_id' : body.get('partner_id'),
            'order_type' : 'WEB',
            'x_studio_agsi_order_id' : "",
            'party_customer' : "",
            'x_studio_reconcile_model' : 0,
            'pricelist_id': 0,
            'order_line' : [],
            'company_id' : 1,
            'note' : ''
        }
        data = body.get('data', False)
        order_line = data.get('order_line')
        new_sale_order['partner_id'] = data.get('partner_id')
        new_sale_order['order_type'] = data.get('order_type')
        new_sale_order['x_studio_agsi_order_id'] = data.get('x_studio_agsi_order_id')
        new_sale_order['party_customer'] = data.get('party_customer')
        new_sale_order['x_studio_reconcile_model'] = data.get('x_studio_reconcile_model')
        new_sale_order['pricelist_id'] = data.get('pricelist_id')      
        new_sale_order['date_order'] = data.get('date_order')
        note_to_odoo = ''
        note = data.get('note', '')
        ref_no = data.get("ref_no", ' ')
        if note:
            note_to_odoo = 'Note : ' + data.get('note')
        if ref_no:
            note_to_odoo = note_to_odoo + '. Ref No : ' + data.get("ref_no")        
        
        new_sale_order['note'] = note_to_odoo
        line_detail = self.detail_line_webclinic(order_line)
        new_sale_order['order_line'] = line_detail
        
        return new_sale_order
    
    def get_final_id_pricelist(self, pricelist_id_api, special_provider, customer_code):
        """
            Get final pricelist of partner sent from API
            61 = id pricelist for special provider
        """
        
        if customer_code in special_provider:
            return 58
        else:
            return False
    
    def get_pricelist_customer(self, partner):
        """ 
            note:
            Every customer or client that have spesial or mitra, need to inform to IT first. 
            then IT will create the partner in Odoo and setup the pricelist
            
            """

        pricelist_id = False
        pricelist_obj = self.env['product.pricelist']
        tag_pricelist = partner.category_id and partner.category_id.name or False
        pricelist = pricelist_obj.search([('name', '=', tag_pricelist)])
        if pricelist:
            pricelist_id = pricelist.id

        return pricelist_id


    def get_product(self, line):
        try:
            product_tmpl_obj = self.env['product.template']
            product_obj = self.env['product.product']
            default_code = line[2].get('default_code')

            # Lock table product_template (prevent race condition)
            request.env.cr.execute("BEGIN;")
            self.env.cr.execute("LOCK TABLE product_template IN EXCLUSIVE MODE")
            
            if default_code:

                # Cari ulang setelah lock
                product_tmpl = product_tmpl_obj.search([('default_code', '=', default_code)])
                prod_categ_id = 103

                if not product_tmpl:
                    product_tmpl = product_tmpl_obj.create({
                        'name': line[2].get('product_name'),
                        'type': 'consu',
                        'default_code': default_code,
                        'categ_id': line[2].get('prod_categ_id') or prod_categ_id,
                        'invoice_policy': 'order',
                        'uom_id': 1,
                        'uom_po_id': 1
                    })
                    
                product = product_obj.search([('product_tmpl_id', '=', product_tmpl.id)])

                return product

        except Exception as err:
            request.env.cr.rollback()
            _logger.info(err)

    def detail_line_webclinic(self, order_line):  
        last_vals = []    
        
        vals = {
            'product_id' : '',
            'booking_id' : '',
            'patient_name' : '',
            'product_uom_qty': 1,  # karena setiap patient sudah dipisah linenya, maka qty nya pasti selalu 1
            'price_unit': 0,
            'tax_id' : [],
            'company_id' : 1 # default company used

        }    
        # price_unit = 100 # later will take base on pricelist. but now it will take the price from the clinic app
        
        product_discount = 671
        discount_line = []

        
        for index, line in enumerate(order_line): 
            
            if line[2].get('product_id') == product_discount:
                discount_line = order_line.pop(index)
                continue
            
            product = self.get_product(line)
            
            vals_in = {
                'product_id' : product.id,
                'booking_id' : '',
                'patient_name' : '',
                'product_uom_qty': 1,  # karena setiap patient sudah dipisah linenya, maka qty nya pasti selalu 1
                'price_unit': 0,
                'tax_id': [],
                'company_id' : 1  # default company used
            }
                
            vals_in['product_id'] = product.id
            vals_in['booking_id'] = line[2].get('booking_id')
            vals_in['patient_name'] = line[2].get('patient_name')  
            vals_in['price_unit'] = line[2].get('price_unit') 
            vals_in['price_subtotal'] = line[2].get('price_unit')  * 1
        
            last_vals.append((0,0,vals_in))
        
        if discount_line and float(discount_line[2].get('price_unit')) > 0:
            try:
                discount_line[2]['price_unit'] = - (float(discount_line[2]['price_unit']))
            except Exception as err:
                discount_line[2]['price_unit'] = - (int(discount_line[2]['price_unit']))
            last_vals.append(discount_line)
        
        return last_vals
    
    def prepare_partner(self, line):
        patien = {}
        patien['name'] = line[2].get('patient_name')
        patien['email'] = line[2].get('email')
        patien['phone'] = line[2].get('no_telp')
        patien['email'] = line[2].get('email')
        patien['company_type'] = 'company'
        patien['ref'] = line[2].get('customer_code_ref')
        
        return patien
    
    def create_patient_to_partner(self, line):
        
        partner = self.prepare_partner(line)
        
        try:
            create_cust = self.env['res.partner'].sudo().create(partner)
        except Exception as err:
            _logger.info("Error when creating partner")
            _logger.info(err)
    
    def api_post_web_clinic_multiple_cust_and_product(self, body, **kwargs):
        """
        keterangan harcode :  1 adalah id untuk partner pt.genomik solidaritas indonesia. 
        """
        try:
            quotation = self.prepare_quotation(body)
            sale_order_id = self.create(quotation)
            sale_order_id.flush()
            partner = sale_order_id.partner_id
            
            payment_status = body['data'].get('payment_status', '')
            
            date_order = body['data'].get('date_order')
            date_order_object = datetime.strptime(date_order, "%Y-%m-%d")
            
            amount_untaxed = 0
            validation_errors = []
            
            for so_line in sale_order_id.order_line:
                amount_untaxed += so_line.price_subtotal
                
            sale_order_id.amount_untaxed = amount_untaxed
            sale_order_id.amount_total = amount_untaxed
            if sale_order_id.partner_id.id == 1:
                return {
                    "status" : "succes",
                    "order_number": sale_order_id.name,
                    "status_order": sale_order_id.state
                }                   
            sale_order_id.action_confirm()
            for picking in sale_order_id.picking_ids:
                for move in picking.move_ids_without_package:
                    for move_line in move.move_line_ids:
                        move_line.qty_done = move.product_uom_qty
                picking.button_validate()
            
            if payment_status == 'paid':
                
                invoice_method = {
                        'advance_payment_method': 'delivered'
                        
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
                
                if validation_errors:
                    return validation_errors
                    
                create_inv.create_invoices()
                
                ### overwrite account of product discount in invoice
                self.assign_account_to_product_discount(sale_order_id)
                
                for invoice in sale_order_id.invoice_ids:                   
                    inv_date = date_order_object
                    invoice.invoice_date_due = inv_date
                    invoice.invoice_date = inv_date
                    invoice.date = inv_date
                    
                    if invoice.state != 'posted': 
                        invoice.action_post()
                    
           
            return {
                    "status" : "succes",
                    "order_number": sale_order_id.name,
                    "status_order": sale_order_id.state
                }
        
        except Exception as err:
            return {
                "code" : "201",
                "Error detail" : str(err)
            }
    
    def api_post_sotc_with_available_cust(self, body, **kwargs):
        new_sale_order = body.get('data', False)
        uid = kwargs.get('uid', 1)
        validation_errors = []
        
        MANUAL_INVOICES = ['AGSI_PRT034184', 'AGSI-PRT034185', 'AGSI-PRT034186', 'AGSI-PRT034187']
        PARTNERS_SPECIAL_PRICE = ['BKS_KL000023', 'PRT-787-414-5648', 'PRT-664-060-1862', 'PRT-692-483738']
        try:
            if new_sale_order:
                product_obj = self.env['product.product']
                lines_detail = self.detail_line(new_sale_order)
                fields = ['id', 'name']
                patient = []
                if new_sale_order.get('customer_code_ref'):
                    domain = [('ref', '=', new_sale_order.get('customer_code_ref'))]
                
                data = request.env['res.partner'].sudo().search_read(
                    domain=domain, fields=fields)
                
                if not data:
                    domain_cust_name = [('name', '=', new_sale_order.get('customer_name'))]
                    
                    data = request.env['res.partner'].sudo().search_read(
                        domain=domain_cust_name, fields=fields)
                
                if data:
                    new_sale_order['partner_id'] = data[0].get('id')

                if not new_sale_order.get('order_type'):
                    validation_errors.append({
                        "attribute": 'order_type',
                        "error": 'Order Type is Required (not defined correctly in Request Body)'
                    })
                product_uom_qty = 0

                for line in new_sale_order.get('order_line', []):
                    if line[2].get('product_id'):
                        
                        product = product_obj.search([('product_tmpl_id', '=', line[2].get('product_id'))])
                        
                        if product :
                            line[2]['product_id'] = product.id
                    else:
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

                so_obj = request.env['sale.order'].search(
                    [('x_studio_agsi_order_id', '=', new_sale_order.get('x_studio_agsi_order_id')), ('state', '!=' , 'cancel')], limit=1)
                
                if so_obj:
                    validation_errors.append({
                        "attribute": 'x_studio_agsi_order_id',
                        "error": 'Order ID already exists in Sales Order %s' % so_obj.name
                    })
                    
                    return validation_errors
                
                if validation_errors:
                    return validation_errors
                
                date_from_api = new_sale_order.get('date_order')
                date_object_from_api = datetime.strptime(date_from_api, "%Y-%m-%d")
                amount_untaxed = 0
                partner = self.env['res.partner'].search([('id', '=', new_sale_order['partner_id'])])

                if new_sale_order['pricelist_id'] not in [27,43]: # only change other than 27. 17 is retail and the price is same as price in the website. no spesial other type of price
                    pricelist_id = self.get_pricelist_customer(partner)
                    if pricelist_id:
                        new_sale_order['pricelist_id'] = pricelist_id
                        
                pricelist = self.env['product.pricelist'].search([('id', '=', new_sale_order['pricelist_id'])])
                
                for pricelist_obj in pricelist:     
                    index_line_detail = 0                               
                    for line in lines_detail:
                        for item_ids in pricelist_obj.item_ids:
                            # here no need to change the product_id as done in line of SO,because product_id from api same with the product template id.
                            if line[2].get('product_id') == item_ids.product_tmpl_id.id:
                                lines_detail[index_line_detail][2]['price_unit'] = item_ids.fixed_price
                                index_line_detail += 1
                                break

                if new_sale_order.get('patient', []):
                    new_sale_order.pop('patient', [])
                
                new_sale_order['order_line'] = lines_detail
                
                ################
                ### Clean / Remove field is not there in quotation and not use anymore in this api proses
                ################
                
                new_sale_order.pop('customer_name', None)
                new_sale_order.pop('customer_code_ref', None)
                
                

                sale_order_id = self.with_user(uid).create(new_sale_order)
                
                price_unit = 0.0
                
                prod_categ_nipt_id = 86
                prod_categ_lsg_id = 94
                prod_categ_aquamarine_id = 96
                pricelist_provider_id = 31
                
                nipt_and_lsg_provider = False
                aquamarine_and_provider = False
                for so_line in sale_order_id.order_line:
                    
                    if so_line.product_id.categ_id.id in (prod_categ_nipt_id, prod_categ_lsg_id) and sale_order_id.pricelist_id.id == pricelist_provider_id:
                        nipt_and_lsg_provider = True
                    
                    if not aquamarine_and_provider:
                        if so_line.product_id.categ_id.id == prod_categ_aquamarine_id and sale_order_id.pricelist_id.id == pricelist_provider_id:
                            aquamarine_and_provider = True

                    product = so_line.product_id.with_context(
                        partner=partner,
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
                            so_line.price_unit = order_line_so[2]['price_unit']
                        else:
                            so_line.price_unit = price_unit
                
                sale_order_id.action_confirm()                
                
                for picking in sale_order_id.picking_ids:
                    accounting_date = new_sale_order.get('date_order')
                    picking.accounting_date = accounting_date
                    picking.action_assign()
                
                for picking in sale_order_id.picking_ids:
                    for move in picking.move_ids_without_package:
                        for move_line in move.move_line_ids:
                            move_line.qty_done = move.product_uom_qty
                    picking.button_validate()
                
                ####################
                ### Untuk semua transaksi yang diinput langsung di agsi, tidak perlu dicreate invoice. dianggap semua ditagihkan. namun, jika ternyata ada transaksi retail atau dokter yang diinput dari agsi, kemungkinan besar itu harganya salah. dan perlu diupdate di quotation. sehingga tidak perlu cancel2 invoice, karena invoicenya memang belum dicreate.
                ####################

                return {
                        "order_number": sale_order_id.name,
                        "status_order": sale_order_id.state,
                        "invoice_status": sale_order_id.invoice_status
                    }
                
                
                ####################
                ### semua code ke bawah sudah tidak dijalankan karena sudah di return di atas.
                ####################
                
                if not nipt_and_lsg_provider and not aquamarine_and_provider:
                    sale_journal = self.env['account.journal'].search([('type', '=', 'sale')])
                    create_inv = self.env['sale.advance.payment.inv'].with_context(active_model='sale.order',
                                                                                active_ids=sale_order_id.ids).sudo().create(
                        {
                            'advance_payment_method': 'delivered'
                        })
                    
                    create_inv.create_invoices_gsi(product_uom_qty, sale_journal.id, date_object_from_api)
                    
                    self.assign_account_to_product_discount(sale_order_id)

                    for invoice in sale_order_id.invoice_ids:
                        
                        self.env.cr.execute(
                            f"""UPDATE account_move SET journal_id = {sale_journal.id} WHERE id = {invoice.id}""")
                        invoice.action_post()
                        inv_date = date_object_from_api
                        
                        invoice.invoice_date_due = invoice.invoice_date
                        
                        create_date = sale_order_id.create_date
                        inv_date_month_list = create_date.month
                        inv_date_month_year = create_date.year
                        
                        inv_date_month_list_ = str(inv_date_month_list)
                        inv_name = invoice.name
                        
                        list_of_seq = []
                        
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
                        
                        self.update_name_invoice_line(so_obj_1, payment_reference_nya)

                        for line_ids_inv in invoice.line_ids:
                            line_ids_inv.date = new_sale_order.get('date_order')
                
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
            
            return {"err" : str(err)}
    
    def api_post_sotc(self, create_cust, body, **kwargs):
        new_sale_order = body.get('data', False)
        uid = kwargs.get('uid', 1)
        validation_errors = []
        sample_date = ''
        booking_id = ''
        patient_name = ''
        email = ''
        MANUAL_INVOICES = ['AGSI_PRT034184', 'AGSI-PRT034185', 'AGSI-PRT034186', 'AGSI-PRT034187']
        if new_sale_order:
            lines_detail = self.detail_line(new_sale_order)
            
            patient = []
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
                
            if validation_errors:
                return validation_errors

            if new_sale_order.get('patient', []) not in patient:
                patient.append(new_sale_order.get('patient', []))

            so_obj = request.env['sale.order'].search(
                [('x_studio_agsi_order_id', '=', new_sale_order.get('x_studio_agsi_order_id')), ('state', '!=' , 'cancel')], limit=1)
            
            if so_obj:
                validation_errors.append({
                    "attribute": 'x_studio_agsi_order_id',
                    "error": 'Order ID already exists in Sales Order %s' % so_obj.name
                })
                
                return validation_errors
            
            date_from_api = new_sale_order.get('date_order')
            date_object_from_api = datetime.strptime(date_from_api, "%Y-%m-%d")
            amount_untaxed = 0
            partner_obj = self.env['res.partner'].search([('id', '=', new_sale_order['partner_id'])])            
            pricelist = self.env['product.pricelist'].search([('id', '=', new_sale_order['pricelist_id'])])
            
            for pricelist_obj in pricelist:     
                index_line_detail = 0                               
                for line in lines_detail:
                    for item_ids in pricelist_obj.item_ids:
                        if line[2].get('product_id') == item_ids.product_tmpl_id.id:
                            lines_detail[index_line_detail][2]['price_unit'] = item_ids.fixed_price
                            index_line_detail += 1
                            break

            if new_sale_order.get('patient', []):
                new_sale_order.pop('patient', [])
            
            # if new_sale_order.get('customer_code_ref'):    
            new_sale_order.pop('customer_code_ref', None)
                
            new_sale_order['order_line'] = lines_detail

            sale_order_id = self.with_user(uid).create(new_sale_order)
            
            price_unit = 0.0
            
            prod_categ_nipt_id = 86
            prod_categ_lsg_id = 94
            pricelist_provider_id = 31
            product_template_obj = self.env['product.template']
            prod_nipt_record_ids = product_template_obj.search([('categ_id', '=', prod_categ_nipt_id)])
            product_nipt_ids = [prod.id for prod in prod_nipt_record_ids]
            
            prod_lsg_record_ids = product_template_obj.search([('categ_id', '=', prod_categ_lsg_id)])
            product_lsg_ids = [prod.id for prod in prod_lsg_record_ids]
            
            nipt_and_lsg_provider = False
            
            for so_line in sale_order_id.order_line:
                if so_line.product_id.id in product_nipt_ids + product_lsg_ids and sale_order_id.pricelist_id.id == pricelist_provider_id:
                    nipt_and_lsg_provider = True
                    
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
                        so_line.price_unit = order_line_so[2]['price_unit']
                    else:
                        so_line.price_unit = price_unit
                        
            sale_order_id.action_confirm()
            
            for picking in sale_order_id.picking_ids:
                accounting_date = new_sale_order.get('date_order')
                picking.accounting_date = accounting_date
                picking.action_assign()
                
            for picking in sale_order_id.picking_ids:
                for move in picking.move_ids_without_package:
                    for move_line in move.move_line_ids:
                        move_line.qty_done = move.product_uom_qty
                picking.button_validate()
                
            ####################
            ### for those in MANUAL_INVOICES list, it will immediately not create invoce and no need to check the product. but for other provider need to check the products (lsg and nipt )
            ####################
                        
            if sale_order_id.partner_id.ref in MANUAL_INVOICES:
                return {
                    "order_number": sale_order_id.name,
                    "status_order": sale_order_id.state,
                    "invoice_status": sale_order_id.invoice_status
                }
                
            ####################
            ### for those in MANUAL_INVOICES list, it will immediately not create invoce and no need to check the product. but for other provider need to check the products (lsg and nipt ). below is the other provider
            ####################
            
            if not nipt_and_lsg_provider:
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
                    
                    # self._cr.execute(
                    #     f"""UPDATE account_move SET journal_id = {sale_journal.id} WHERE id = {invoice.id}""")
                    invoice.action_post()
                    inv_date = date_object_from_api
                    invoice.invoice_date_due = invoice.invoice_date
                    create_date = sale_order_id.create_date
                    inv_date_month_list = create_date.month
                    inv_date_month_year = create_date.year
                    count_of_days = calendar.monthrange(inv_date_month_year, inv_date_month_list)
                    
                    inv_date_month_list_ = str(inv_date_month_list)
                    inv_name = invoice.name
                    list_of_seq = []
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

                    self.update_name_invoice_line(so_obj_1, payment_reference_nya)

                    for line_ids_inv in invoice.line_ids:
                        line_ids_inv.date = new_sale_order.get('date_order')

                    # These code remarked because the patient already save in sale.order.line it self.

                    # for patient_data in patient:
                    #     for data_patient in patient_data:
                    #         if 'invoice_number' not in data_patient[2] and 'partner_name' not in data_patient[2] and 'order_id' not in data_patient[2]:
                    #             data_patient[2]['invoice_number'] = invoice.name
                    #             data_patient[2]['order_id'] = sale_order_id.x_studio_agsi_order_id
                    #             data_patient[2]['partner_name'] = invoice.partner_id.name

                    #         self.env['patient.table'].with_user(uid).create(data_patient[2])
                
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
                [('x_studio_agsi_order_id', '=', new_sale_order.get('x_studio_agsi_order_id')), ('state', '!=' , 'cancel')], limit=1)
            
            if so_obj:
                validation_errors.append({
                    "attribute": 'x_studio_agsi_order_id',
                    "error": 'Order ID already exists in Sales Order %s' % so_obj.name
                })
                
                return validation_errors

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
            pricelist = self.env['product.pricelist'].search([('id', '=', new_sale_order['pricelist_id'])])
            
            for order_line in new_sale_order['order_line']:
                for pricelist_obj in pricelist:     
                    index_line_detail = 0                               
                    for line in lines_detail:
                        for item_ids in pricelist_obj.item_ids:
                            if line[2].get('product_id') == item_ids.product_tmpl_id.id:
                                lines_detail[index_line_detail][2]['price_unit'] = item_ids.fixed_price
                                index_line_detail += 1
                                break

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
                
                create_date = sale_order_id.create_date
                inv_date_month_list = create_date.month
                inv_date_month_year = create_date.year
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
                # self.env.cr.execute(
                #     f"""UPDATE account_move SET sequence_number = {int(hasil_inv_name1)} WHERE id = {invoice.id}""")
                if len(inv_date_month_list_) == 1:
                    str_name = inv_name[0:9] + '0' + inv_date_month_list_ + '/' + hasil_inv_name1
                elif len(inv_date_month_list_) == 2:
                    str_name = inv_name[0:9] + inv_date_month_list_ + '/' + hasil_inv_name1

                # invoice.name = str_name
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
                [('x_studio_agsi_order_id', '=', new_sale_order.get('x_studio_agsi_order_id')), ('state', '!=' , 'cancel')], limit=1)
            
            if so_obj:
                validation_errors.append({
                    "attribute": 'x_studio_agsi_order_id',
                    "error": 'Order ID already exists in Sales Order %s' % so_obj.name
                })
                
                return validation_errors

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
            pricelist = self.env['product.pricelist'].search([('id', '=', new_sale_order['pricelist_id'])])
            
            for order_line in new_sale_order['order_line']:
                for pricelist_obj in pricelist:     
                    index_line_detail = 0                               
                    for line in lines_detail:
                        for item_ids in pricelist_obj.item_ids:
                            if line[2].get('product_id') == item_ids.product_tmpl_id.id:
                                lines_detail[index_line_detail][2]['price_unit'] = item_ids.fixed_price
                                index_line_detail += 1
                                break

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
                # invoice.date = inv_date
                invoice.invoice_date_due = inv_date
                
                create_date = sale_order_id.create_date
                inv_date_month_list = create_date.month
                inv_date_month_year = create_date.year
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
                # self.env.cr.execute(
                #     f"""UPDATE account_move SET sequence_number = {int(hasil_inv_name1)} WHERE id = {invoice.id}""")
                if len(inv_date_month_list_) == 1:
                    str_name = inv_name[0:9] + '0' + inv_date_month_list_ + '/' + hasil_inv_name1
                elif len(inv_date_month_list_) == 2:
                    str_name = inv_name[0:9] + inv_date_month_list_ + '/' + hasil_inv_name1

                # invoice.name = str_name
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

                # self.env.cr.execute(
                #     f"""UPDATE account_move SET invoice_date = '{new_sale_order.get('date_order')}', date = '{new_sale_order.get('date_order')}' WHERE id = {invoice.id}""")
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
            so_obj = request.env['sale.order'].search([('x_studio_agsi_order_id', '=', new_sale_order.get('x_studio_agsi_order_id')), ('state', '!=' , 'cancel')], limit=1)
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
    
    
    def handle_delivery_cost(self, delivery_service_type, product_ids):
        """
            Flag Tipe Layanan :
            - Walkin (Walk In)
            - HS (Home Service Tanpa Ongkir), bukan product NIPT. yg pakai ongkir hanya product NIPT PRIME
            - HSJak (Home Service Dengan Ongkir Jakarta + 100k)
            - HSLuar (Home Service Dengan Ongkir Luar Jakarta + 200k)
        """
        nipt_prime = 2818
        hs_jak = 59
        hs_luar_jak = 60
        pricelist_delivery_cost_product = 3144
        cost = 0        
        delivery_cost_line = []
        pricelist_delivery_cost = False
        if delivery_service_type == 'HSJak':
            pricelist_delivery_cost = self.env['product.pricelist'].browse([hs_jak])
        elif delivery_service_type == 'HSLuar':
            pricelist_delivery_cost = self.env['product.pricelist'].browse([hs_luar_jak])
        
        if pricelist_delivery_cost:
            num_product_home_service = []
            for item in pricelist_delivery_cost.item_ids:
                if item.product_tmpl_id.id in product_ids:
                    num_product_home_service.append(item.product_tmpl_id.id)
                    if cost == 0:
                        cost = item.fixed_price
                    
            if cost and len(num_product_home_service) == 1:
                delivery_cost_line = [
                            0,
                            0,
                            {
                            "product_id": pricelist_delivery_cost_product,
                            "product_uom_qty": 1,
                            "price_unit": cost
                            }
                        ]
            
        return delivery_cost_line
    
    def api_post_sale_order_with_available_cust(self, body, **kwargs):
        """
         1. life_style_genomic_ids  : LSG akan menggunakan harga retail, dimana bisa ditambahkan voucher discount untuk customer. baik customer retail maupun dokter.
                                        tapi pada umumnya adalah dokter.
         2. prod_aquamarine_record_ids  : adalah category product yg dikhususkan akan otomatis masuk ke revenue.
         3. nipt_btd : merupakan product dengan nama nipt prime, yg mana ini pasti dokter. sehingga pricelist/segmentasi dipaksa ke web dokter. sehingga harganya juga harga retail
        """
        
        try:            
            new_sale_order = body.get('data', False)
            validation = self.api_validation(new_sale_order)
            delivery_service_type = new_sale_order.get('delivery_service_type', False)
            product_template_obj = self.env['product.template']
            product_ids = []
            if validation:
                return validation
            uid = kwargs.get('uid', 1)
            validation_errors = []
            amount_type = False
            x_reconcile_model_id = new_sale_order.get('x_studio_reconcile_model', False)
            on_the_spot_method_payment = 15
            disc_prod_id = 671
            if new_sale_order:
                nipt_btd = [2818]
                life_style_genomic_id = [2627]                

                lines_detail = self.detail_line_web(new_sale_order)
                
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
                    if product_template_obj.search([('id', '=', (line[2].get('product_id'))), ('product_utilize', '=', False)]):
                        product_ids.append(line[2].get('product_id'))
                    
                    product_uom_qty = line[2].get('product_uom_qty')   # order line/item come from website is always 1. that is why we assign it like this

                journal_id_ = 0
                cek_account_journal_in_reconce_model = self.env['account.reconcile.model'].search(
                    [('id', '=', new_sale_order['x_studio_reconcile_model'])])
                for reconce_model in cek_account_journal_in_reconce_model:
                    journal_id_ = reconce_model.x_studio_journal_bank.id

                if 'journal_id' not in new_sale_order:
                    new_sale_order['journal_id'] = journal_id_

                
                time_now = datetime.now()
                current_time = time_now.strftime("%H:%M:%S")
                
                dateorder_ = new_sale_order.get('date_order') + " " + current_time
                dateorder_datetime_object = datetime.strptime(dateorder_, "%Y-%m-%d %H:%M:%S")
                date_from_api = new_sale_order.get('date_order')
                date_object_from_api = datetime.strptime(date_from_api, "%Y-%m-%d")

                amount_untaxed = 0
                
                pricelist_id_website_dokter = 57
                if new_sale_order['pricelist_id'] == 43:
                    new_sale_order['pricelist_id'] = pricelist_id_website_dokter
                    
                pricelist = self.env['product.pricelist'].browse([new_sale_order['pricelist_id']])
                
                for order_line in new_sale_order['order_line']:                    

                    if body.get('data').get('order_line')[0][2].get('product_id') in nipt_btd:
                        new_sale_order['pricelist_id'] = pricelist_id_website_dokter   # di sini sengaja dipaksa menajdi id segmentasi web dokter nipt prime(2818) memang untuk dokter saja. dan saat ini proses pengiriman pricelist id nya masih develoment di agsi dan di web

                    elif body.get('data').get('order_line')[0][2].get('product_id') in life_style_genomic_id:
                        # pricelist_id_website_dokter = 57  #PRICELIST INI TIDAK ADA DI SEGMENTASI, KARENA INI SENGAJA DIBUAT LOGICNYA DI ODOO SAJA
                        new_sale_order['pricelist_id'] = pricelist_id_website_dokter   # di sini akan mengambil pricelist website dokter, yang mana ini bisa beda harga dengan harga pricelist dokter

                    for pricelist_obj in pricelist:     
                        index_line_detail = 0                               
                        for line in lines_detail:
                            for item_ids in pricelist_obj.item_ids:
                                if line[2].get('product_id') == item_ids.product_tmpl_id.id:
                                    lines_detail[index_line_detail][2]['price_unit'] = item_ids.fixed_price
                                    index_line_detail += 1
                                    break
                            
                if new_sale_order.get('patient', []):
                    new_sale_order.pop('patient', [])                
                
                if delivery_service_type:
                    delivery_cost_line = self.handle_delivery_cost(delivery_service_type, product_ids)                    
                    if delivery_cost_line:
                        lines_detail.append(delivery_cost_line)
                        
                new_sale_order['order_line'] = lines_detail
                
                sale_order_id = self.with_user(uid).create(new_sale_order)
                id_so = sale_order_id.id
                sale_order_id.write({
                    'date_order': new_sale_order.get('date_order')
                })
                
                for so_line in sale_order_id.order_line:

                    amount_untaxed += so_line.price_subtotal
                    sale_order_id.amount_untaxed = amount_untaxed
                    sale_order_id.amount_total = amount_untaxed

                    if so_line.product_id.id == disc_prod_id:
                        for order_line_so in new_sale_order.get('order_line', []):
                            if order_line_so[2].get('product_id') == disc_prod_id:
                                so_line.price_unit = order_line_so[2]['price_unit']
                    
                    
                if sale_order_id.amount_total <= 10:
                    return {
                    "order_number": sale_order_id.name,
                    "status_order": sale_order_id.state,
                    "invoice_status": sale_order_id.invoice_status
                    }
                    
                sale_order_id.action_confirm()
                    
                for picking in sale_order_id.picking_ids:
                    for move in picking.move_ids_without_package:
                        for move_line in move.move_line_ids:
                            move_line.qty_done = move.product_uom_qty
                    picking.button_validate()
                invoice_method = {
                    'advance_payment_method': 'delivered'                        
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
                    # invoice.date = inv_date
                    invoice.invoice_date_due = inv_date
                    if invoice.state != 'posted':    # in thise case if the invoice mehtod is 'delivered' it has not posted yet, but if it is precentage (DOWNPAYMENT) it posted in customize code
                        invoice.action_post()

                    create_date = sale_order_id.create_date
                    inv_date_month_list = create_date.month
                    inv_date_month_year = create_date.year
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
                    # self.env.cr.execute(
                    #     f"""UPDATE account_move SET sequence_number = {int(hasil_inv_name1)} WHERE id = {invoice.id}""")
                    if len(inv_date_month_list_) == 1:
                        str_name = inv_name[0:9] + '0' + inv_date_month_list_ + '/' + hasil_inv_name1
                    elif len(inv_date_month_list_) == 2:
                        str_name = inv_name[0:9] + inv_date_month_list_ + '/' + hasil_inv_name1

                    # invoice.name = str_name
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
                        
                        downpayment_product_id = 151    
                        discount_product_id = 671
                        concat_patient_name = ''
                        concat_booking_id = ''
                        for order_line in so_obj_1.order_line:
                            if order_line.product_id.id not in (downpayment_product_id,discount_product_id):
                                concat_patient_name += order_line.patient_name or '' + '-'
                                concat_booking_id += order_line.booking_id or '' + '-'
                        for order_line in so_obj_1.order_line:
                            if order_line.product_id.id == downpayment_product_id:
                                order_line.patient_name = concat_patient_name
                                order_line.booking_id = concat_booking_id
                                        
                    invoice.write({
                        'payment_reference': payment_reference_nya
                    })

                    # for move_line_1 in invoice.line_ids:
                    #     self.env.cr.execute(
                    #         f"""UPDATE account_move_line SET name = '{payment_reference_nya}' WHERE id = {move_line_1.id}""")
                        
                    self.update_name_invoice_line(so_obj_1, payment_reference_nya)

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
                    # self.env.cr.execute(
                    #     f"""UPDATE account_move SET invoice_date = '{date_object_from_api}', date = '{date_object_from_api}' WHERE id = {invoice.id}""")
                    # for line_ids_inv in invoice.line_ids:
                    #     self.env.cr.execute(
                    #         f"""UPDATE account_move_line SET date = '{date_object_from_api}' WHERE id = {line_ids_inv.id}""")
                
                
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
            x_reconcile_model_id = new_sale_order.get('x_studio_reconcile_model', False)
            on_the_spot_method_payment = 15
            if new_sale_order:
                nipt_btd = [2818]
                life_style_genomic_id = [2627]
                # product_aquamarine_ids = [2889,2890,2891,2892,2893,2894,2895,2896,2897,2898,2899,2900,2901,2902,2903,2904]
                # lsg = [2627]
                # nipt = [2818]
                # nipt_except_nipt_prime = [1208,2347,2357,2358,2752,2753,1946]
                
                lines_detail = self.detail_line_web(new_sale_order)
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
                # current_time_object = datetime.strptime(current_time, "%H:%M:%S")
                dateorder_ = new_sale_order.get('date_order') + " " + current_time
                dateorder_datetime_object = datetime.strptime(dateorder_, "%Y-%m-%d %H:%M:%S")
                date_from_api = new_sale_order.get('date_order')
                date_object_from_api = datetime.strptime(date_from_api, "%Y-%m-%d")

                sale_order_id = None
                amount_untaxed = 0
                partner_obj = self.env['res.partner'].search([('id', '=', new_sale_order['partner_id'])])                
                
                pricelist_id_website_dokter = 57
                if new_sale_order['pricelist_id'] == 43:
                    new_sale_order['pricelist_id'] = pricelist_id_website_dokter
                    
                pricelist = self.env['product.pricelist'].browse([new_sale_order['pricelist_id']])
                
                for order_line in new_sale_order['order_line']:
                    
                    if body.get('data').get('order_line')[0][2].get('product_id') in nipt_btd:
                        
                        new_sale_order['pricelist_id'] = pricelist_id_website_dokter   # di sini sengaja dipaksa menajdi id segmentasi dokter nipt prime(2818) memang untuk dokter saja. dan saat ini proses pengiriman pricelist id nya masih develoment di agsi dan di web
                    
                    elif body.get('data').get('order_line')[0][2].get('product_id') in life_style_genomic_id:
                        # pricelist_id_website_dokter = 57   #PRICELIST INI TIDAK ADA DI SEGMENTASI, KARENA INI SENGAJA DIBUAT LOGICNYA DI ODOO SAJA
                        new_sale_order['pricelist_id'] = pricelist_id_website_dokter   # di sini akan mengambil pricelist website dokter, yang mana ini bisa beda harga dengan harga pricelist dokter
                        
                    for pricelist_obj in pricelist:     
                        index_line_detail = 0                               
                        for line in lines_detail:
                            for item_ids in pricelist_obj.item_ids:
                                if line[2].get('product_id') == item_ids.product_tmpl_id.id:
                                    lines_detail[index_line_detail][2]['price_unit'] = item_ids.fixed_price
                                    index_line_detail += 1
                                    break
                                
                if new_sale_order.get('patient', []):
                    new_sale_order.pop('patient', [])
                new_sale_order['order_line'] = lines_detail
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

                # if so_line:
                    for order_line_so in new_sale_order.get('order_line', []):
                        if price_unit == 0.0:
                            print('order_line_so[2]', order_line_so[2])
                            so_line.price_unit = order_line_so[2]['price_unit']
                        else:                            
                            print('price_unit', price_unit)
                            so_line.price_unit = price_unit
                            
                if sale_order_id.amount_total <= 10:
                    return {
                    "order_number": sale_order_id.name,
                    "status_order": sale_order_id.state,
                    "invoice_status": sale_order_id.invoice_status
                    }
                    
                sale_order_id.action_confirm()
                
                for picking in sale_order_id.picking_ids:
                    for move in picking.move_ids_without_package:
                        for move_line in move.move_line_ids:
                            move_line.qty_done = move.product_uom_qty
                    picking.button_validate()

                invoice_method = {
                    'advance_payment_method': 'delivered'                        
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
                    # invoice.date = inv_date
                    invoice.invoice_date_due = inv_date
                    
                    create_date = sale_order_id.create_date
                    
                    inv_date_month_list = create_date.month
                    inv_date_month_year = create_date.year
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
                    # self.env.cr.execute(
                    #     f"""UPDATE account_move SET sequence_number = {int(hasil_inv_name1)} WHERE id = {invoice.id}""")
                    if len(inv_date_month_list_) == 1:
                        str_name = inv_name[0:9] + '0' + inv_date_month_list_ + '/' + hasil_inv_name1
                    elif len(inv_date_month_list_) == 2:
                        str_name = inv_name[0:9] + inv_date_month_list_ + '/' + hasil_inv_name1

                    # invoice.name = str_name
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
                        
                        downpayment_product_id = 151    
                        discount_product_id = 671
                        concat_patient_name = ''
                        concat_booking_id = ''
                        for order_line in so_obj_1.order_line:
                            if order_line.product_id.id not in (downpayment_product_id,discount_product_id):
                                concat_patient_name += order_line.patient_name or '' + '-'
                                concat_booking_id += order_line.booking_id or '' + '-'
                        for order_line in so_obj_1.order_line:
                            if order_line.product_id.id == downpayment_product_id:
                                order_line.patient_name = concat_patient_name
                                order_line.booking_id = concat_booking_id

                    invoice.write({
                        'payment_reference': payment_reference_nya
                    })

                    # for move_line_1 in invoice.line_ids:
                    #     self.env.cr.execute(
                    #         f"""UPDATE account_move_line SET name = '{payment_reference_nya}' WHERE id = {move_line_1.id}""")
                    
                    self.update_name_invoice_line(so_obj_1, payment_reference_nya)
                    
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
                    # self.env.cr.execute(
                    #     f"""UPDATE account_move SET invoice_date = '{date_object_from_api}', date = '{date_object_from_api}' WHERE id = {invoice.id}""")
                    # for line_ids_inv in invoice.line_ids:
                    #     self.env.cr.execute(
                    #         f"""UPDATE account_move_line SET date = '{date_object_from_api}' WHERE id = {line_ids_inv.id}""")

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
            # self.send_email_log_error(new_sale_order)
            exc_type, exc_obj, exc_tb = sys.exc_info()
            fname = os.path.split(exc_tb.tb_frame.f_code.co_filename)[1]
            print('error request sale-order exception model: ', exc_type, fname, exc_tb.tb_lineno)
            _logger.info("errrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrrr")
            _logger.info(exc_tb.tb_lineno)
            return {"err" : str(err)}
        
    
    def send_email_log_error(self, new_sale_order):

        try:
            
            
            mail_pool = self.env['mail.mail']

            values = {}

            base_url = request.env['ir.config_parameter'].sudo().get_param('web.base.url')
            base_url += '/web#id=%d&view_type=form&model=%s' % (self.id, self._name)

            body_email = """
                                <a href=%s></a> Error found.<br><br>
                                Thank you.<br><br>
                                GSI Admin
                            """ % (str(new_sale_order))

            subject_email = 'Quotation %s has been confirmed test' % self.name

            values.update({'subject': subject_email})
            values.update({'email_from': 'No-Reply@gsilab.id'})
            values.update({'email_to': 'henro.tanjung@gsilab.id'})                
            values.update({'body_html': body_email})
            values.update({
                'res_id': self.id})  # [optional] here is the record id, where you want to post that email after sending
            values.update({
                'model': 'sale.order'})  # [optional] here is the object(like 'project.project')  to whose record id you want to post that email after sending
            msg_id = mail_pool.sudo().create(values)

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

    # @staticmethod
    def send_email_to_user(self):

        try:
            smtp_obj = self.env['ir.mail_server']
            smtp_obj_active = smtp_obj.sudo().search([('active', '=', True)])
            
            if smtp_obj_active:
                mail_pool = self.env['mail.mail']

                values = {}

                base_url = request.env['ir.config_parameter'].sudo().get_param('web.base.url')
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
                values.update({'email_cc': 'Eri.Murniasih@gsilab.id'})
                values.update({'body_html': body_email})
                values.update({
                    'res_id': self.id})  # [optional] here is the record id, where you want to post that email after sending
                values.update({
                    'model': 'sale.order'})  # [optional] here is the object(like 'project.project')  to whose record id you want to post that email after sending
                msg_id = mail_pool.sudo().create(values)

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
            smtp_obj_active = smtp_obj.sudo().search([('active', '=', True)])
            
            if smtp_obj_active:
                mail_pool = self.env['mail.mail']

                values = {}

                base_url = request.env['ir.config_parameter'].sudo().get_param('web.base.url')
                base_url += '/web#id=%d&view_type=form&model=%s' % (self.id, self._name)

                body_email = """
                                    <a href=%s>%s</a> has been created, Please approve.<br><br>
                                    Thank you.<br><br>
                                    GSI Admin
                                """ % (base_url, self.name)

                subject_email = 'Quotation %s has been created ' % self.name

                values.update({'subject': subject_email})
                values.update({'email_from': 'No-Reply@gsilab.id'})
                values.update({'email_to': 'Budi.Hermawan@gsilab.id'})
                # values.update({'email_to': 'henro.tanjung@gsilab.id'})
                values.update({'body_html': body_email})
                values.update({
                    'res_id': self.id}) 
                values.update({
                    'model': 'sale.order'})
                msg_id = mail_pool.sudo().create(values)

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
        webclinic_user_id = 65
        admin_user_id = 2
        
        if self.partner_id.id == 1:
            for line in self.order_line:
                if line.product_id.invoice_policy == 'delivery':
                    raise UserError("Customer Pt. Genomik solidaritas Indonesia, conflict with invoice policy of the product")
          
        if self.env.user.login == 'ontserviceprovider@gsilab.id':            
            self.request_approval()
            self.send_email_to_approver()
            
        else:    
            res = super(SaleOrder, self).action_confirm()
                    
            for order in self:
                if order.create_uid.id not in (agsi_user_id, webclinic_user_id, admin_user_id):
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
    
    def _action_launch_stock_rule(self, previous_product_uom_qty=False):
        """
        Launch procurement group run method with required/custom fields genrated by a
        sale order line. procurement group will launch '_run_pull', '_run_buy' or '_run_manufacture'
        depending on the sale order line product rule.
        keterangan hardcode:
        1 adalah customer PT. Genomik solidaritas indonesia. itu di skip, karena conflict dengan rule location oleh customer tersebut.
        """
        precision = self.env['decimal.precision'].precision_get('Product Unit of Measure')
        procurements = []
        for line in self:
            if line.order_id.partner_id.id == 1:
                break
            line = line.with_company(line.company_id)
            if line.state != 'sale' or not line.product_id.type in ('consu','product'):
                continue
            qty = line._get_qty_procurement(previous_product_uom_qty)
            if float_compare(qty, line.product_uom_qty, precision_digits=precision) >= 0:
                continue

            group_id = line._get_procurement_group()
            if not group_id:
                group_id = self.env['procurement.group'].create(line._prepare_procurement_group_vals())
                line.order_id.procurement_group_id = group_id
            else:
                # In case the procurement group is already created and the order was
                # cancelled, we need to update certain values of the group.
                updated_vals = {}
                if group_id.partner_id != line.order_id.partner_shipping_id:
                    updated_vals.update({'partner_id': line.order_id.partner_shipping_id.id})
                if group_id.move_type != line.order_id.picking_policy:
                    updated_vals.update({'move_type': line.order_id.picking_policy})
                if updated_vals:
                    group_id.write(updated_vals)

            values = line._prepare_procurement_values(group_id=group_id)
            product_qty = line.product_uom_qty - qty

            line_uom = line.product_uom
            quant_uom = line.product_id.uom_id
            product_qty, procurement_uom = line_uom._adjust_uom_quantities(product_qty, quant_uom)
            procurements.append(self.env['procurement.group'].Procurement(
                line.product_id, product_qty, procurement_uom,
                line.order_id.partner_shipping_id.property_stock_customer,
                line.name, line.order_id.name, line.order_id.company_id, values))
        if procurements:
            self.env['procurement.group'].run(procurements)
        return True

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