"""Atomic event processing and deterministic historical replay."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from . import drive, field, geometry, propagation, retune, seating
from .input import Problem, dump, validate

ENTITIES = {
    'curtain': (), 'route': ('source', 'point', 'kind'), 'profile': (),
    'amplifier': ('source',), 'emission': ('source', 'band'), 'candidate': ('candidate_id',),
    'occupancy': (), 'arrival': ('source', 'point', 'kind', 'band'),
    'seat': ('point', 'band'), 'tail': ('band',), 'loop': ('band',), 'gate': (), 'release': (),
    'seating': ('person',), 'rehearsal': (),
}


def connect(path, read_only=False):
    target = Path(path).resolve().as_uri() + '?mode=ro' if read_only else path
    db = sqlite3.connect(target, uri=read_only, isolation_level=None, timeout=0.25)
    db.execute('PRAGMA foreign_keys=ON')
    return db


def initialize(db):
    statements = [
        '''CREATE TABLE IF NOT EXISTS scene (
        id TEXT PRIMARY KEY, mode TEXT NOT NULL, revision INTEGER NOT NULL,
        next_tick INTEGER NOT NULL, N INTEGER NOT NULL, initial TEXT NOT NULL)''',
        '''CREATE TABLE IF NOT EXISTS event (
        scene TEXT NOT NULL REFERENCES scene(id), id TEXT NOT NULL, revision INTEGER NOT NULL,
        request TEXT NOT NULL, receipt TEXT NOT NULL,
        PRIMARY KEY(scene,id), UNIQUE(scene,revision))''',
    ]
    for table, keys in ENTITIES.items():
        columns = ''.join(f'{key} TEXT NOT NULL,' for key in keys)
        primary = ','.join(('scene', 'revision', *keys))
        statements.append(f'''CREATE TABLE IF NOT EXISTS {table} (
            scene TEXT NOT NULL, revision INTEGER NOT NULL, {columns} data TEXT NOT NULL,
            PRIMARY KEY({primary}), FOREIGN KEY(scene,revision) REFERENCES event(scene,revision))''')
    db.executescript('BEGIN IMMEDIATE;\n' + ';\n'.join(statements) + ';\nCOMMIT;')


def rows_at(db, scene, revision, table):
    names = ENTITIES[table]
    columns = ','.join((*names, 'data'))
    order = ','.join(names) or 'revision'
    return {tuple(row[:-1]): json.loads(row[-1]) for row in db.execute(
        f'SELECT {columns} FROM {table} WHERE scene=? AND revision=? ORDER BY {order}', (scene, revision)
    )}


def front(db, scene):
    return db.execute('SELECT mode,revision,next_tick,N,initial FROM scene WHERE id=?', (scene,)).fetchone()


def tick(db, scene, revision, mode, config, data):
    result = {}
    seating_report = isinstance(data.get('seating'), dict)
    if seating_report and not isinstance(config.get('seating'), dict):
        # A seating report needs the creation-time roster and caps.
        raise Problem('INVALID_INPUT', 'seating report without seating create config')
    seating_on = mode == 'run' and isinstance(config.get('seating'), dict) and seating_report
    occupancy = None
    if mode in ('field', 'run') and not seating_on:
        field.check_occupancy(config, data)
        occupancy = {'area': data['f'], 'counts': data['occupancy']}
        result['occupancy'] = {(): occupancy}
    if mode in ('geometry', 'run'):
        previous = rows_at(db, scene, revision, 'curtain').get(())
        position, routes = geometry.snapshot(config, data, previous)
        result.update(curtain={(): position}, route=routes)
        if mode == 'run' and occupancy is not None:
            occupancy['area'] = position['area']
    previous_amps = {}
    current_profile = None
    if mode in ('drive', 'run'):
        previous_amps = {key[0]: value for key, value in
                         rows_at(db, scene, revision, 'amplifier').items()}
        prepared = drive.prepare(previous_amps, data)
        current_profile = rows_at(db, scene, revision, 'profile')[()]['profile']
        action = data['profile_action']
        if mode == 'run' and not seating_on:
            profile, decision, candidates = retune.choose(
                action, current_profile, prepared, config, occupancy, routes, data['mic'])
            result['candidate'] = candidates
        else:
            # Seating reports only ever carry the instructor's KEEP/SET gear.
            profile, decision = action.get('profile', current_profile), {'status': action['kind']}
        amplifiers, bands = drive.account(profile, prepared)
        result.update(profile={(): {**decision, 'profile': profile}},
                      amplifier={(source,): row for source, row in amplifiers.items()}, emission=bands)
    if mode == 'field':
        routes = propagation.synthetic_routes(data['paths'])
        bands = {(source, band): row for source, values in data['emitted'].items() for band, row in values.items()}
        result.update(route=routes, emission=bands)
    if seating_on:
        report = data['seating']
        ledger = seating.load_ledger(db, scene)
        current_conditions = {key: data[key] for key in seating.CONDITION_KEYS}
        plan = seating.plan_segment(config, revision, current_conditions, report,
                                   ledger, previous_amps, current_profile)
        occupancy = {'area': position['area'], 'counts': plan['adopted']['counts']}
        result['occupancy'] = {(): occupancy}
        measure = field.measure(config, occupancy, routes, bands, data['mic'])
        result.update(measure)
        caps = seating.person_caps(config)
        result['seating'] = seating.current_seating_rows(
            plan, measure, revision, report, ledger, caps)
        result['rehearsal'] = {(): plan}
        return result
    if mode in ('field', 'run'):
        result.update(field.measure(config, occupancy, routes, bands, data['mic']))
    return result


def process(db, command, event, before_commit=None):
    event = validate(event, command)
    scene, eid, data = event['scene'], event['event'], event['input']
    request = dump({'command': command, 'event': event})
    db.execute('BEGIN IMMEDIATE')
    try:
        existing = db.execute('SELECT request,receipt FROM event WHERE scene=? AND id=?', (scene, eid)).fetchone()
        if existing is not None:
            if request != existing[0]:
                raise Problem('EVENT_CONFLICT')
            db.commit()
            return json.loads(existing[1])
        state = front(db, scene)
        if state and state[0] != command:
            raise Problem('MODE_CONFLICT')
        if event['action'] == 'create':
            if state:
                raise Problem('SCENE_EXISTS')
            revision = next_tick = 0
            result = {}
            db.execute('INSERT INTO scene VALUES (?,?,?,?,?,?)', (scene, command, 0, 0, event['N'], dump(data)))
            if command in ('run', 'drive'):
                result['profile'] = {(): {'status': 'INITIAL', 'profile': data['profile']}}
                result['amplifier'] = {(source,): row for source, row in drive.initial().items()}
        else:
            if state is None:
                raise Problem('SCENE_NOT_FOUND')
            _, previous_revision, next_tick, N, initial = state
            if event['expected_revision'] != previous_revision:
                raise Problem('REVISION_CONFLICT')
            if event['tick'] != next_tick:
                raise Problem('TICK_ORDER')
            if next_tick >= N:
                raise Problem('SCENE_COMPLETE')
            result = tick(db, scene, previous_revision, command, json.loads(initial), data)
            revision, next_tick = previous_revision + 1, next_tick + 1
            db.execute('UPDATE scene SET revision=?,next_tick=? WHERE id=?', (revision, next_tick, scene))
        receipt = {'scene': scene, 'event': eid, 'mode': command, 'revision': revision, 'next_tick': next_tick}
        for name in ('release', 'gate', 'profile'):
            if name in result:
                receipt[name] = result[name][()]['status']
        if 'profile' in result and 'candidate' in result['profile'][()]:
            receipt['selected'] = result['profile'][()]['candidate']
        if 'rehearsal' in result:
            receipt['seating'] = result['rehearsal'][()]['summary']
        db.execute('INSERT INTO event VALUES (?,?,?,?,?)', (scene, eid, revision, request, dump(receipt)))
        for table, rows in result.items():
            placeholders = ','.join('?' for _ in range(3 + len(ENTITIES[table])))
            db.executemany(f'INSERT INTO {table} VALUES ({placeholders})',
                           [(scene, revision, *key, dump(value)) for key, value in rows.items()])
        if before_commit is not None:
            before_commit()
        db.commit()
        return receipt
    except BaseException:
        db.rollback()
        raise


def report(db, scene, revision=None):
    db.execute('BEGIN')
    try:
        state = front(db, scene)
        if not state:
            raise Problem('SCENE_NOT_FOUND')
        mode, latest, _, N, _ = state
        revision = latest if revision is None else revision
        row = db.execute('SELECT request,receipt FROM event WHERE scene=? AND revision=?', (scene, revision)).fetchone()
        if not row:
            raise Problem('REVISION_NOT_FOUND')
        entities = {}
        for table, keys in ENTITIES.items():
            entities[table] = [{**dict(zip(keys, key)), **value}
                               for key, value in rows_at(db, scene, revision, table).items()]
        seating_view = None
        if entities['seating']:
            seating_view = {
                'assignment': {row['person']: row['zone'] for row in entities['seating']},
                'people': entities['seating'],
                'plan': entities['rehearsal'][0] if entities['rehearsal'] else None,
            }
        return {'scene': scene, 'mode': mode, 'N': N, 'revision': revision,
                'request': json.loads(row[0]), 'receipt': json.loads(row[1]),
                'entities': entities, 'seating': seating_view}
    finally:
        db.rollback()


def audit(db, scene):
    db.execute('BEGIN')
    try:
        if not front(db, scene):
            raise Problem('SCENE_NOT_FOUND')
        with closing(sqlite3.connect(':memory:', isolation_level=None)) as replay:
            replay.execute('PRAGMA foreign_keys=ON')
            initialize(replay)
            requests = db.execute('SELECT revision,request FROM event WHERE scene=? ORDER BY revision', (scene,)).fetchall()
            for revision, request in requests:
                try:
                    raw = json.loads(request)
                    receipt = process(replay, raw['command'], raw['event'])
                    if receipt['scene'] != scene or receipt['revision'] != revision:
                        return {'status': 'AUDIT_DIFFERENCE', 'table': 'event', 'revision': revision}
                except (Problem, ValueError, TypeError, KeyError, sqlite3.Error):
                    return {'status': 'AUDIT_DIFFERENCE', 'table': 'event', 'revision': revision}
            for table in ('scene', 'event', *ENTITIES):
                key = 'id' if table == 'scene' else 'scene'
                query = f'SELECT * FROM {table} WHERE {key}=? ORDER BY ' + (
                    'id' if table == 'scene' else ','.join(('revision', *ENTITIES.get(table, ()))))
                actual = db.execute(query, (scene,)).fetchall()
                expected = replay.execute(query, (scene,)).fetchall()
                for index in range(max(len(actual), len(expected))):
                    old = actual[index] if index < len(actual) else None
                    new = expected[index] if index < len(expected) else None
                    if old != new:
                        return {'status': 'AUDIT_DIFFERENCE', 'table': table, 'row': index,
                                'actual': old, 'expected': new}
        return {'status': 'OK', 'scene': scene, 'events': len(requests)}
    finally:
        db.rollback()
