"""Private data on this Home Assistant only: the house file and the family list."""
import json
import os
import re
import tempfile
import threading

ID = re.compile(r'^[a-z0-9]{1,20}$')
ROOM = re.compile(r'^[a-z0-9]{1,20}$')
PHOTO = re.compile(r'^data:image/jpeg;base64,[A-Za-z0-9+/=]{1,120000}$')
PICTURE = re.compile(r'^data:image/(webp|jpeg|png);base64,[A-Za-z0-9+/=]{100,3000000}$')
TRACKER = re.compile(r'^(person|device_tracker)\.[a-z0-9_]{1,120}$')
SENSOR = re.compile(r'^binary_sensor\.[a-z0-9_]{1,120}$')
CAMERA = re.compile(r'^camera\.[a-z0-9_]{1,120}$')
PRIVATE_CAMERA = re.compile(r'owlet|nursery|crib|baby|bed_?room|bath', re.I)
LOOK = {'skin': 5, 'hair': 9, 'shirt': 7, 'beard': 4, 'glass': 1}
STYLES = {'short', 'side', 'curly', 'long', 'bob', 'pony', 'bun', 'wisps', 'bald', 'wavy', 'braids', 'cropcurl', 'thin'}


class Refused(ValueError):
    pass


def need(ok, why):
    if not ok:
        raise Refused(why)


def number(v, low, high):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and low <= v <= high


def text(v, most):
    need(isinstance(v, str) and 0 < len(v.strip()) <= most and v.isprintable(), 'Names need 1 to %d letters.' % most)
    return v.strip()


def clean_person(p):
    need(isinstance(p, dict) and isinstance(p.get('id'), str) and ID.match(p['id']), 'A person has a bad id.')
    out = {'id': p['id'], 'name': text(p.get('name'), 24), 'group': p.get('group'), 'age': p.get('age')}
    need(out['group'] in ('home', 'visitor') and out['age'] in ('baby', 'kid', 'adult', 'dog'), 'A person has a bad type.')
    look = p.get('look') or {}
    need(isinstance(look, dict), 'A face has a bad choice.')
    out['look'] = {k: look[k] for k, top in LOOK.items() if isinstance(look.get(k), int) and not isinstance(look[k], bool) and 0 <= look[k] <= top}
    if look.get('style') in STYLES:
        out['look']['style'] = look['style']
    if p.get('photo'):
        need(isinstance(p['photo'], str) and PHOTO.match(p['photo']), 'That photo is too big or not a JPEG.')
        out['photo'] = p['photo']
    if p.get('tracker'):
        need(isinstance(p['tracker'], str) and TRACKER.match(p['tracker']), 'That phone is not allowed.')
        out['tracker'] = p['tracker']
    if p.get('own'):
        need(isinstance(p['own'], str) and ROOM.match(p['own']), 'That room is not known.')
        out['own'] = p['own']
    if number(p.get('here_until'), 0, 1e11):
        out['here_until'] = p['here_until']
    return out


def clean_family(f):
    need(isinstance(f, dict) and isinstance(f.get('people'), list) and 1 <= len(f['people']) <= 40, 'The family list needs 1 to 40 people.')
    people = [clean_person(p) for p in f['people']]
    need(len({p['id'] for p in people}) == len(people), 'Two people have the same id.')
    cams = []
    need(isinstance(f.get('cameras', []), list) and len(f.get('cameras', [])) <= 12, 'Too many cameras.')
    for c in f.get('cameras', []):
        need(isinstance(c, dict) and isinstance(c.get('entity'), str) and CAMERA.match(c['entity']), 'That camera is not allowed.')
        name = text(c.get('name'), 30)
        need(not PRIVATE_CAMERA.search(c['entity'] + ' ' + name), 'Baby, bedroom and bathroom cameras never go on this screen.')
        cams.append({'name': name, 'entity': c['entity']})
    out = {'people': people, 'cameras': cams}
    if f.get('eggs'):
        need(isinstance(f['eggs'], str) and re.match(r'^\d{4}-\d\d-\d\d$', f['eggs']), 'That date is not valid.')
        out['eggs'] = f['eggs']
    return out


def clean_house(h):
    need(isinstance(h, dict) and h.get('kind') == 'house_brain_family_map_house.v1', 'That is not a house file.')
    rooms = h.get('rooms')
    need(isinstance(rooms, dict) and 1 <= len(rooms) <= 40 and all(ROOM.match(r) for r in rooms), 'The house file has bad rooms.')
    out = {}
    for key, r in rooms.items():
        need(isinstance(r, dict) and number(r.get('stay'), .1, 600), 'A room is missing how long people stay.')
        spots, near = r.get('spots'), r.get('near')
        need(isinstance(spots, list) and 1 <= len(spots) <= 12 and all(isinstance(s, list) and len(s) == 2 and all(number(v, 0, 100) for v in s) for s in spots), 'A room has bad places.')
        need(isinstance(near, list) and near and all(isinstance(n, str) and n in rooms and n != key for n in near), 'A room has bad doors.')
        out[key] = {'name': text(r.get('name'), 30), 'stay': r['stay'], 'spots': spots, 'near': near}
        if r.get('sensor'):
            need(isinstance(r['sensor'], str) and SENSOR.match(r['sensor']), 'A room has a bad sensor.')
            out[key]['sensor'] = r['sensor']
        if r.get('bed') is True:
            out[key]['bed'] = True
    for key, r in out.items():
        need(all(key in out[n]['near'] for n in r['near']), 'A door only goes one way.')
    need(all(isinstance(h.get(p), str) and PICTURE.match(h[p]) for p in ('day', 'night')), 'The house pictures are missing.')
    need(number(h.get('ratio'), .3, 3), 'The house picture has no size.')
    return {'kind': h['kind'], 'rooms': out, 'day': h['day'], 'night': h['night'], 'ratio': h['ratio'], 'family': clean_family(h.get('family'))}


class Store:
    def __init__(self, folder='/data'):
        self.folder, self.lock = folder, threading.RLock()
        self.house = self._load('house.json', clean_house)
        self.family = self._load('family.json', clean_family) or (self.house or {}).get('family')
        self.score = self._load('score.json', lambda s: {k: int(s[k]) for k in ('right', 'wrong')}) or {'right': 0, 'wrong': 0}

    def _load(self, name, clean):
        try:
            with open(os.path.join(self.folder, name), encoding='utf-8') as f:
                return clean(json.load(f))
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _save(self, name, value):
        path = os.path.join(self.folder, name)
        handle, temp = tempfile.mkstemp(dir=self.folder)
        try:
            with os.fdopen(handle, 'w', encoding='utf-8') as f:
                json.dump(value, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            if os.path.exists(path):        # keep one step back
                os.replace(path, path + '.previous')
            os.replace(temp, path)
        except BaseException:
            if os.path.exists(temp):
                os.unlink(temp)
            raise

    def set_house(self, h):
        h = clean_house(h)
        with self.lock:
            self._save('house.json', h)
            self.house = h
            if not self.family:
                self.family = h['family']

    def set_family(self, f):
        f = clean_family(f)
        with self.lock:
            self._save('family.json', f)
            self.family = f

    def vote(self, right):
        with self.lock:
            self.score['right' if right else 'wrong'] += 1
            self._save('score.json', self.score)
