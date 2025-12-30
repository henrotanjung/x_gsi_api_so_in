# -*- coding: utf-8 -*-
{
    'name': "API module for GSI",
    'version': "1.0",
    'author': "Xapiens",
    'category': "Tools",
    'summary': "API Management Tools",
    'description': """
        API Management Tools
        Handle API GSI (Sales Order)
        (Updated 19 July 2021) - sequence number for invoices revision
    """,
    'license': 'LGPL-3',
    'data': [
        # 'views/rest_api_view.xml',
        # 'views/sales_inherit_view.xml',
        'security/ir.model.access.csv',
    ],
    'depends': [
        'base',
        'sale',
        'sale_stock',
        'stock',
        'stock_landed_costs',
        # 'stock_picking_back2draft',
        'account',
        'product',
    ],
    'application': True,
}