from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit

from .desk import CondensateDesk
from .schema import ContractError, encode, key


BODY_LIMIT = 512 * 1024
LOOKUP_ROUTE = '/api/order-walk'
EXPOSURE_ROUTE = '/api/outcomes'
EXPERIMENT = False
ROUTES = [
    ('GET', '/healthz', 'open'), ('GET', '/routes', 'open'), ('GET', '/api/status', 'publisher'),
    ('POST', '/api/releases', 'publisher'), ('POST', LOOKUP_ROUTE, 'reader'),
]
if EXPERIMENT:
    ROUTES.append(('POST', EXPOSURE_ROUTE, 'reader'))
ROUTE_MAP = {(method, route): permission for method, route, permission in ROUTES}
CONFLICTS = {'command_conflict', 'revision_conflict', 'feedback_conflict'}


@dataclass(frozen=True, slots=True)
class Identity:
    actor: str
    publisher: bool
    replay: bool


class Gateway:
    def __init__(self, auth_file):
        configured = json.loads(Path(auth_file).read_text(encoding='utf-8'))
        identities = {}
        for item in configured['accounts']:
            digest = bytes.fromhex(item['token_sha256'])
            if len(digest) != 32 or digest in identities:
                raise ValueError('gateway identity digests must be distinct SHA-256 values')
            identities[digest] = Identity(key(item['actor'], 'actor'), item.get('publisher') is True, item.get('replay') is True)
        self.identities = identities

    def identify(self, authorization):
        scheme, _, raw = (authorization or '').partition(' ')
        if scheme.casefold() != 'bearer' or not raw or len(raw) > 256:
            return None
        presented = sha256(raw.encode('utf-8')).digest()
        for digest, identity in self.identities.items():
            if compare_digest(presented, digest):
                return identity
        return None

    @staticmethod
    def enforce_time(identity, body):
        if 'at' in body and not identity.replay:
            raise ContractError('time_override_denied', 'only a replay identity can set evaluation time')


class RequestHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(8)
        super().setup()

    def log_message(self, fmt, *values):
        super().log_message('%s status=%s', self.command, values[1] if len(values) > 1 else '-')

    def response(self, status, body):
        data = encode(body).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def error(self, status, code, detail):
        self.response(status, {'error': {'code': code, 'detail': detail}})

    @classmethod
    def payload(cls, handler):
        mime = handler.headers.get_content_type()
        if mime != 'application/json':
            raise ContractError('unsupported_content', mime)
        headers = handler.headers.get_all('Content-Length')
        if not headers or len(headers) != 1 or handler.headers.get_all('Transfer-Encoding'):
            raise ContractError('invalid_length', 'a nonchunked length is required')
        try:
            available = int(headers[0])
        except (ValueError, OverflowError):
            raise ContractError('invalid_length', 'expected byte count') from None
        if not 0 < available <= BODY_LIMIT:
            raise ContractError('body_limit', 'oversized or empty request')
        data = handler.rfile.read(available)
        if available != len(data):
            raise ContractError('invalid_length', 'client stopped sending data')
        parsed = json.loads(data.decode(), object_pairs_hook=cls.object_fields, parse_constant=cls.bad_constant)
        if not isinstance(parsed, dict):
            raise ContractError('invalid_body', 'supply business fields in an object')
        return parsed

    @staticmethod
    def bad_constant(value):
        raise ContractError('invalid_number', value)

    @staticmethod
    def object_fields(pairs):
        output = {}
        for name, value in pairs:
            if name in output:
                raise ContractError('duplicate_field', name)
            output[name] = value
        return output

    def do_GET(self):
        self.dispatch(ROUTE_MAP, 'GET')

    def do_POST(self):
        self.dispatch(ROUTE_MAP, 'POST')

    def dispatch(self, registrations, verb):
        try:
            target = urlsplit(self.path)
            path = target.path
            if target.fragment or target.query:
                raise ContractError('url_parameters', 'route does not accept a query string')
            clearance = registrations.get((verb,path))
            if clearance is None:
                return self.error(404, 'not_found', path)
            if clearance == 'open':
                health = {'status':'ok','service':'condensateops'}
                listing = {'routes':[dict(method=m,path=p,permission=a) for m,p,a in ROUTES]}
                return self.response(200, health if path == '/healthz' else listing)
            actor = self.server.gateway.identify(self.headers.get('Authorization'))
            if not actor:
                return self.error(401, 'identity_required', 'credentials required')
            if clearance == 'publisher' and not actor.publisher:
                return self.error(403,'publisher_required','this route requires a publishing identity')
            body = self.payload(self) if verb == 'POST' else None
            application = self.server.desk
            if path == '/api/status':
                reply = application.status()
            elif path == '/api/releases':
                reply = application.publish(body)
            else:
                self.server.gateway.enforce_time(actor, body)
                runner = application.lookup if path == LOOKUP_ROUTE else application.feedback
                reply = runner(body, actor.actor)
            return self.response(200, reply)
        except ContractError as fault:
            return self.contract_error(fault)
        except (ValueError, RecursionError):
            return self.error(400,'malformed_request','invalid JSON or URL')
        except sqlite3.OperationalError as busy:
            return self.busy_response(busy)

    def contract_error(self, failure):
        codes = {'body_limit':413, 'unsupported_content':415, 'identity_required':401,
                 'publisher_required':403, 'actor_mismatch':403, 'time_override_denied':403}
        code = failure.code
        return self.error(codes.get(code, 409 if code in CONFLICTS else 400), code, str(failure))

    def busy_response(self, error):
        locks = (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
        if getattr(error,'sqlite_errorcode',None) not in locks:
            raise error
        return self.error(503, 'try_again', 'retry after the current publication')



def serve(host, port, database, credentials):
    with ThreadingHTTPServer((host, port), RequestHandler) as server:
        server.desk = CondensateDesk(database)
        server.gateway = Gateway(credentials)
        server.serve_forever()
