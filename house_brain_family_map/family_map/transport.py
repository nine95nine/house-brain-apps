"""Read-only link to Home Assistant. Only GET, only through the Supervisor proxy."""
import json
import re
import urllib.request

BASE = 'http://supervisor/core/api'
ENTITY = re.compile(r'^[a-z_]{2,40}\.[a-z0-9_]{1,160}$')
READ_DOMAINS = {'binary_sensor', 'sensor', 'person', 'device_tracker', 'weather', 'sun'}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('redirects are not followed')


class Client:
    def __init__(self, token, base=BASE):
        if not token:
            raise ValueError('started without a Home Assistant sign-in')
        self.token, self.base = token, base
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def _get(self, path, limit, timeout):
        request = urllib.request.Request(self.base + path, headers={'Authorization': 'Bearer ' + self.token})
        with self.opener.open(request, timeout=timeout) as reply:
            raw = reply.read(limit + 1)
            if len(raw) > limit:
                raise ValueError('the answer was too big')
            return raw, reply.headers.get('Content-Type', '')

    def state(self, entity):
        if not ENTITY.match(entity) or entity.split('.')[0] not in READ_DOMAINS:
            raise ValueError('that reading is not allowed')
        return json.loads(self._get('/states/' + entity, 200_000, 6)[0])

    def states(self):
        rows = json.loads(self._get('/states', 12_000_000, 25)[0])
        if not isinstance(rows, list):
            raise ValueError('Home Assistant sent no list')
        return rows

    def picture(self, entity):
        if not ENTITY.match(entity) or not entity.startswith('camera.'):
            raise ValueError('that camera is not allowed')
        raw, kind = self._get('/camera_proxy/' + entity, 6_000_000, 12)
        kind = kind.split(';')[0].strip().lower()
        if kind not in ('image/jpeg', 'image/png', 'image/webp'):
            raise ValueError('the camera sent no picture')
        return raw, kind
