from odoo import http, fields, registry
from odoo.http import request, route
from odoo.tools.config import config

import werkzeug
from ..lib import jwt
import datetime
import functools
import json
import base64
import logging
from odoo.tools.misc import DEFAULT_SERVER_DATETIME_FORMAT,\
    DEFAULT_SERVER_DATE_FORMAT

_logger = logging.getLogger(__name__)
secret_key = config.options.get('jwt_secret_key', '3a6690aa6e6e87f6cd176b47b1410b70ededddce')
token_expired = config.options.get('jwt_token_expired', 2592000)


def _response(headers, body, status=200, request_type='http'):
    if request_type == 'json':
        response = {}
        response['error'] = [{
            'code': status,
            'message': body['message'],
        }]
        response['route'] = True
        return response
    try:
        fixed_headers = {str(k): v for k, v in headers.items()}
    except Exception:
        fixed_headers = headers
    response = werkzeug.Response(response=json.dumps(
        body), status=status, headers=fixed_headers)
    return response


def token_required(f):
    @functools.wraps(f)
    def wrapper(*args, **kw):
        headers = dict(request.httprequest.headers.items())
        auth = headers.get('Authorization', None)
        # Ref
        # https://github.com/mgonto/auth0-python-flaskapi-sample/blob/master/server.py
        if not auth:
            return {'error': {'code': 403, 'message': 'No Authorization'}}
        parts = auth.split()
        if parts[0].lower() != 'bearer':
            return {'error': {'code': 403, 'message': 'Authorization header must start with Bearer'}}
        elif len(parts) == 1:
            return {'error': {'code': 403, 'message': 'Token not found'}}
        elif len(parts) > 2:
            return {'error': {'code': 403, 'message': 'Authorization header must be Bearer + \s + token'}}
        token = parts[1]
        try:
            data = jwt.decode(token, secret_key)
            kw['uid'] = data['uid']
            request.uid = data['uid']
        except Exception:
            return {'error': {'code': 401, 'message': 'Token is invalid'}}
        response = f(*args, **kw)
        return response
    return wrapper


def log_request(func):
    @functools.wraps(func)
    def wrapper(*aargs, **kwargs):
        def date_converter(o):
            if isinstance(o, datetime.datetime):
                return o.strftime(DEFAULT_SERVER_DATETIME_FORMAT)
            if isinstance(o, datetime.date):
                return o.strftime(DEFAULT_SERVER_DATE_FORMAT)
        vals = {}
        vals['url'] = request.httprequest.url.replace(
            request.httprequest.url_root, '')
        vals['request_method'] = request.httprequest.method
        vals['request_time'] = fields.Datetime.now()
        if hasattr(request, 'jsonrequest'):
            vals['request_body'] = base64.b64encode(
                json.dumps(request.jsonrequest).encode())
        vals['request_header'] = base64.b64encode(
            json.dumps(dict(request.httprequest.headers)).encode())

        # =====================================
        response = func(*aargs, **kwargs)
        # =====================================
        vals['response_time'] = fields.Datetime.now()
        vals['status_code'] = 200
        vals['response_body'] = base64.b64encode(
            json.dumps(response, default=date_converter).encode())

        cr = registry(request.env.cr.dbname).cursor()
        print('cr db', cr)
        request.env['rest.api.log'].with_env(
            request.env(cr=cr)).sudo().create(vals)
        cr.commit()
        print ('response in jwtttt', response)
        return response
    return wrapper


class ApiLogin(http.Controller):

    def _response(self, headers, body, status=200):
        try:
            fixed_headers = {str(k): v for k, v in headers.items()}
        except Exception:
            fixed_headers = headers
        response = werkzeug.Response(
            response=body, status=status, headers=fixed_headers)
        return response

    @route('/api/v1/login', type='json', methods=['POST'], auth='public', csrf=False)
    def get_login(self, **kw):
        body = request.jsonrequest
        username = body.get('username', False)
        password = body.get('password', False)
        grant_type = body.get('grant_type', False)
        refresh_token = body.get('refresh_token', False)
        uid = body.get('user_id', False)
        if grant_type == "refresh_token" and (refresh_token and uid):
            request_result = request.env['rest.cr'].sudo(
            ).get_refresh_token(uid, refresh_token)
            if request_result:
                uid = request_result[0]
                username = request_result[1]
                token = jwt.encode({'uid': uid, 'user': username, 'exp': datetime.datetime.utcnow(
                ) + datetime.timedelta(seconds=token_expired)}, secret_key)
                result = {}
                result['token'] = token.decode('UTF-8')
                result['token_live'] = token_expired
                result['refresh_token'] = refresh_token
                return {'result': result}
            else:
                return {'error': {'code': 401, 'message': 'Invalid Refresh Token'}}

        if username and password:
            uid = request.session.authenticate(
                request.session.db, username, password)  # or request.cr.dbname for dbname
            if uid:
                token = jwt.encode({'uid': uid, 'user': username, 'exp': datetime.datetime.utcnow(
                ) + datetime.timedelta(seconds=token_expired)}, secret_key)
                request_result = request.env['rest.cr'].login(uid)
                if request_result:
                    request_result['token'] = token.decode('UTF-8')
                    request_result['token_live'] = token_expired
                    return {'result': request_result}
                else:
                    return {'error': {'code': 401, 'message': 'Unauthorized Login'}}
            else:
                return {'error': {'code': 401, 'message': 'Invalid Username or Password'}}
        else:
            return {'error': {'code': 400, 'message': 'Invalid Request Parameter'}}