from odoo import models, fields, api

class x_sales_inherit(models.Model):
    _inherit = 'sale.order'

    x_studio_agsi_order_id = fields.Char('aGSI Order ID')

x_sales_inherit