"""Strict event schema and canonical wire values."""
import json
import re
from fractions import Fraction

SOURCES = ('A', 'B')
ZONES = ('Z1', 'Z2')
POINTS = (*ZONES, 'M')
BANDS = ('low', 'high')


class Problem(Exception):
    pass


def require(ok):
    if not ok:
        raise Problem('INVALID_INPUT')


def obj(value, keys):
    require(type(value) is dict and set(value) == set(keys))
    return value


def integer(value, lo, hi):
    require(type(value) is int and lo <= value <= hi)
    return value


def boolean(value):
    require(type(value) is bool)
    return value


def choice(value, *choices):
    require(type(value) is str and value in choices)
    return value


def identity(value):
    require(type(value) is str and re.fullmatch(r'[A-Za-z0-9_-]{1,64}', value))
    return value


def wire(value):
    if isinstance(value, Fraction):
        return value.numerator if value.denominator == 1 else str(value)
    raise TypeError(type(value))


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=wire)


def rational(value, hi):
    if type(value) is int:
        integer(value, -1000, 1000)
    else:
        require(type(value) is str and re.fullmatch(r'-?0*[0-9]{1,4}/0*[0-9]{1,4}', value))
        numerator, denominator = value.split('/')
        n = int(numerator.lstrip('-').lstrip('0') or '0')
        n = -n if numerator.startswith('-') else n
        d = int(denominator.lstrip('0') or '0')
        require(abs(n) <= 1000 and 1 <= d <= 1000)
        value = Fraction(n, d)
    require(0 <= value <= hi)
    return wire(Fraction(value))


def load(stream):
    def pairs(items):
        result = dict(items)
        require(len(result) == len(items))
        return result

    def reject(_):
        raise Problem('INVALID_INPUT')

    try:
        return json.load(stream, object_pairs_hook=pairs, parse_float=reject, parse_constant=reject)
    except ValueError as exc:
        raise Problem('INVALID_INPUT') from exc


def mapping(value, keys, check):
    return {key: check(item) for key, item in obj(value, keys).items()}


def profile(value, actual=False):
    amplitude = 'a' if actual else 'r'

    def band(item):
        obj(item, (amplitude, 'd'))
        integer(item[amplitude], 0, 2 if actual else 3)
        integer(item['d'], 0, 8)
        return item

    return mapping(value, SOURCES, lambda source: mapping(source, BANDS, band))


def half_entry(value):
    def band(item):
        obj(item, ('r', 'd'))
        integer(item['r'], 0, 3)
        integer(item['d'], 0, 8)
        return item

    return mapping(value, BANDS, band)


def action(value, mode):
    require(type(value) is dict)
    choice(value.get('kind'), 'KEEP', 'SET', *(['RETUNE', 'JOIN_RETUNE'] if mode == 'run' else []))
    if value.get('kind') == 'KEEP':
        obj(value, ('kind',))
    elif value.get('kind') == 'SET':
        obj(value, ('kind', 'profile'))
        profile(value['profile'])
    elif value.get('kind') == 'JOIN_RETUNE':
        obj(value, ('kind', 'books', 'quota', 'allow_unproven', 'policy'))
        books = value['books']
        obj(books, SOURCES)
        for source in SOURCES:
            require(type(books[source]) is dict and 1 <= len(books[source]) <= 128)
            for key, entry in books[source].items():
                identity(key)
                half_entry(entry)
        integer(value['quota'], 0, 100000)
        boolean(value['allow_unproven'])
        choice(value['policy'], 'POWER_FIRST', 'COVERAGE_FIRST')
    else:
        obj(value, ('kind', 'candidates'))
        candidates = value['candidates']
        require(type(candidates) is dict and 1 <= len(candidates) <= 16)
        for key, candidate in candidates.items():
            identity(key)
            profile(candidate)


def bounds(value):
    obj(value, ('min', 'max'))
    low, high = (rational(value[key], 100) for key in ('min', 'max'))
    require(Fraction(low) <= Fraction(high))
    return {'min': low, 'max': high}


def synthetic(value):
    obj(value, ('origin', 'pairs'))
    choice(value['origin'], 'SYNTHETIC')

    def pair(paths):
        obj(paths, ('direct', 'reflection'))
        direct, reflected = paths['direct'], paths['reflection']
        obj(direct, ('length', 'status'))
        obj(reflected, ('length', 'status'))
        integer(direct['length'], 0, 20)
        integer(reflected['length'], 2, 28)
        require(reflected['length'] - direct['length'] in (2, 4, 6, 8))
        choice(direct['status'], 'OPEN')
        choice(reflected['status'], 'OPEN', 'PANEL_OFF', 'OCCLUDED')
        return paths

    mapping(value['pairs'], SOURCES, lambda source: mapping(source, POINTS, pair))


def validate(event, command):
    require(type(event) is dict)
    kind = choice(event.get('action'), 'create', 'tick')
    common = {'action', 'scene', 'event', 'expected_revision', 'input'}
    geometry = command in ('geometry', 'run')
    drive = command in ('drive', 'run')
    field = command in ('field', 'run')
    identity(event.get('scene'))
    identity(event.get('event'))
    data = event.get('input')
    if kind == 'create':
        obj(event, common | {'mode', 'version', 'N'})
        choice(event['mode'], command)
        integer(event['version'], 1, 1)
        integer(event['N'], 1, 256)
        integer(event['expected_revision'], 0, 0)
        keys = set()
        if geometry:
            keys.update(('x', 'h', 'j'))
        if drive:
            keys.add('profile')
        if field:
            keys.update(('capacity', 'limits', 'W', 'k'))
        data = dict(obj(data, keys))
        if geometry:
            mapping(data['x'], (*SOURCES, *POINTS), lambda x: integer(x, 0, 20))
            integer(data['h'], 1, 4)
            integer(data['j'], 1, 2)
        if drive:
            profile(data['profile'])
        if field:
            mapping(data['capacity'], ZONES, lambda n: integer(n, 0, 20))
            data['limits'] = mapping(data['limits'], ZONES, lambda z: mapping(z, BANDS, bounds))
            data['k'] = mapping(data['k'], BANDS, lambda k: rational(k, 2))
            integer(data['W'], 1, 64)
    else:
        obj(event, common | {'tick'})
        integer(event['tick'], 0, 256)
        integer(event['expected_revision'], 0, 256)
        keys = set()
        if geometry or field:
            keys.add('f')
        if geometry:
            keys.add('panel')
        if drive:
            keys.update(('health', 'reset', 'profile_action'))
        if field:
            keys.update(('occupancy', 'mic'))
        if command == 'field':
            keys.update(('emitted', 'paths'))
        obj(data, keys)
        if geometry or field:
            integer(data['f'], 0, 2)
        if geometry:
            boolean(data['panel'])
        if drive:
            mapping(data['health'], SOURCES, lambda a: choice(a, 'KEEP', 'FAIL', 'REPAIR'))
            mapping(data['reset'], SOURCES, boolean)
            action(data['profile_action'], command)
        if field:
            mapping(data['occupancy'], ZONES, lambda n: integer(n, 0, 20))
            boolean(data['mic'])
        if command == 'field':
            profile(data['emitted'], actual=True)
            synthetic(data['paths'])
    return {**event, 'input': data}
