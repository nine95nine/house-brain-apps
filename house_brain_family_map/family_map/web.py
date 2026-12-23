"""The page and its small API, reachable only through Home Assistant's own sign-in (ingress)."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import base64
import json
import os
import re

from .store import PRIVATE_CAMERA, Refused

PEERS = {'172.30.32.2'}
WEB = os.path.join(os.path.dirname(__file__), 'web')
TYPES = {'.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.woff2': 'font/woff2'}


def load():
    """Page files are kept as .txt because the public store accepts text only; fonts are base64 text."""
    out = {}
    for stored in os.listdir(WEB):
        name, _, kind = stored[:-4].rpartition('_')
        kind = '.' + kind
        if stored.endswith('.txt') and kind in TYPES:
            with open(os.path.join(WEB, stored), 'rb') as f:
                raw = f.read()
            out[name + kind] = (base64.b64decode(raw) if kind == '.woff2' else raw, TYPES[kind])
    return out


FILES = load()
CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
       "font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'")


def server(runtime, client, store, port=8099, peers=PEERS):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        server_version, sys_version = 'FamilyMap', ''
        timeout = 30

        def log_message(self, *args):
            pass

        def send(self, code, body, kind='application/json'):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            for k, v in {'Content-Type': kind, 'Content-Length': str(len(body)), 'Cache-Control': 'no-store',
                         'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer', 'Content-Security-Policy': CSP}.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def allowed(self):
            if self.client_address[0] in peers:
                return True
            self.close_connection = True
            self.send(403, {'error': 'Open this from Home Assistant.'})
            return False

        def do_GET(self):
            if not self.allowed():
                return
            path = self.path.split('?')[0]
            name = path.lstrip('/') or 'index.html'
            try:
                if name in FILES:
                    return self.send(200, *FILES[name])
                if path == '/api/now':
                    return self.send(200, runtime.now())
                if path == '/api/setup':
                    return self.send(200, {'house': store.house and {k: v for k, v in store.house.items() if k != 'family'}, 'family': store.family})
                if path == '/api/choices':
                    rows = [r for r in client.states() if isinstance(r, dict) and isinstance(r.get('entity_id'), str)]
                    pick = lambda test: sorted([r['entity_id'], str((r.get('attributes') or {}).get('friendly_name') or r['entity_id'])[:60]] for r in rows if test(r['entity_id']))
                    return self.send(200, {'phones': pick(lambda e: re.match(r'(person|device_tracker)\.', e)),
                                           'cameras': [c for c in pick(lambda e: e.startswith('camera.')) if not PRIVATE_CAMERA.search(' '.join(c))]})
                cam = re.match(r'^/api/cam/(\d{1,2})$', path)
                if cam:
                    cams = (store.family or {}).get('cameras', [])
                    if int(cam[1]) >= len(cams):
                        return self.send(404, {'error': 'No such camera.'})
                    return self.send(200, *client.picture(cams[int(cam[1])]['entity']))
                self.send(404, {'error': 'Not found.'})
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
            except Exception:
                self.send(502, {'error': 'Home Assistant did not answer.'})

        def do_POST(self):
            if not self.allowed():
                return
            try:
                size = int(self.headers.get('Content-Length') or -1)
            except ValueError:
                size = -1
            limit = 9_000_000
            if self.headers.get('X-Family-Map') != '1' or not 0 <= size <= limit:
                self.close_connection = True
                return self.send(400, {'error': 'That request was refused.'})
            try:
                body = json.loads(self.rfile.read(size))
                if self.path == '/api/house':
                    store.set_house(body)
                elif self.path == '/api/family':
                    store.set_family(body)
                elif self.path == '/api/dismiss' and isinstance(body, dict) and isinstance(body.get('id'), str):
                    runtime.dismiss(body['id'])
                elif self.path == '/api/vote' and isinstance(body, dict) and isinstance(body.get('right'), bool):
                    store.vote(body['right'])
                else:
                    return self.send(404, {'error': 'Not found.'})
                self.send(200, {'ok': True})
            except Refused as error:
                self.send(400, {'error': str(error)})
            except (ValueError, RecursionError, KeyError, TypeError):
                self.send(400, {'error': 'That file could not be read.'})
            except OSError:
                self.send(500, {'error': 'Saving failed. Nothing was changed.'})

    ThreadingHTTPServer.daemon_threads = True
    return ThreadingHTTPServer(('0.0.0.0', port), Handler)
