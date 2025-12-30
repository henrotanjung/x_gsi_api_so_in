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

class DetailPatient(models.Model):
    
    _name = 'detail.patient'
    
    name = fields.Char('Description')
    move_id = fields.Many2one('account.move')
    product_id = fields.Many2one('product.template')
    booking_id = fields.Char('Booking Id')
    patient_name = fields.Char('Patient Name')