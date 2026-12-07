"""Offline fault-versus-thermal-lock diagnostic bench.

The instructor opens a ticket describing the hall, the early-arrival window,
an energy ceiling for the Z1 low band, the possible opening states and, for
each of up to six beats, the sound trials that may be scheduled.  The planner
reuses :mod:`foldhall.drive` for cooling, reset and emission accounting and
:mod:`foldhall.field`/:mod:`foldhall.propagation` for the table reading, so a
trial plan and an ordinary joint event share one physical rule book.

Only exact Z1 low-band energy readings are accepted while a ticket is running.
Reset receipts, the emitted ledger and the instructor's true state never
become student evidence.  Planning writes nothing into the ordinary scene
tables; ticket progress lives in dedicated ``diag_*`` tables.
"""
import json
import re
from copy import deepcopy
from fractions import Fraction

from . import drive, field, geometry
from .input import BANDS, SOURCES, Problem, dump, identity, integer, mapping, obj, require, wire

MAX_BEATS = 6
MAX_MOVES = 4
MAX_STATES = 8
_RATIONAL = re.compile(r'-?0*[0-9]{1,4}/0*[0-9]{1,4}')


def _validate_profile(value):
    def band(item):
        obj(item, ('r', 'd'))
        integer(item['r'], 0, 3)
        integer(item['d'], 0, 8)
        return item

    return mapping(value, SOURCES, lambda source: mapping(source, BANDS, band))


def _validate_reset(value):
    def flag(item):
        require(type(item) is bool)
        return item

    return mapping(value, SOURCES, flag)


def _validate_state(value):
    obj(value, ('id', 'cause', 'amplifiers'))
    identity(value['id'])
    require(type(value['cause']) is str and 1 <= len(value['cause']) <= 64)

    def amp(item):
        obj(item, ('Q', 'fault', 'locked'))
        integer(item['Q'], 0, 100)
        require(type(item['fault']) is bool and type(item['locked']) is bool)
        return {'Q_after': item['Q'], 'fault': item['fault'], 'locked_after': item['locked']}

    amplifiers = mapping(value['amplifiers'], SOURCES, amp)
    return {'id': value['id'], 'cause': value['cause'], 'amplifiers': amplifiers}


def _validate_move(value):
    obj(value, ('id', 'profile', 'reset'))
    identity(value['id'])
    return {'id': value['id'], 'profile': _validate_profile(value['profile']),
            'reset': _validate_reset(value['reset'])}


def validate(event):
    """Strict schema for ticket issuance and reading events."""
    require(type(event) is dict)
    kind = event.get('action')
    identity(event.get('ticket'))
    data = event.get('input')
    require(type(data) is dict)
    if kind == 'issue':
        obj(event, ('action', 'ticket', 'input'))
        obj(data, ('hall', 'curtain', 'panel', 'W', 'ceiling', 'states', 'moves', 'beats', 'principle'))
        hall = data['hall']
        obj(hall, ('x', 'h', 'j'))
        mapping(hall['x'], (*SOURCES, 'Z1', 'Z2', 'M'), lambda x: integer(x, 0, 20))
        integer(hall['h'], 1, 4)
        integer(hall['j'], 1, 2)
        integer(data['curtain'], 0, 2)
        require(type(data['panel']) is bool)
        integer(data['W'], 1, 64)
        ceiling = data['ceiling']
        if type(ceiling) is int:
            integer(ceiling, 0, 100)
        else:
            require(type(ceiling) is str and _RATIONAL.fullmatch(ceiling))
            ceiling = wire(Fraction(ceiling))
            require(0 <= Fraction(ceiling) <= 100)
        states = data['states']
        require(type(states) is list and 2 <= len(states) <= MAX_STATES)
        require(len({item['id'] for item in states}) == len(states))
        states = [_validate_state(item) for item in states]  # different states may share a cause
        integer(data['beats'], 1, MAX_BEATS)
        moves = data['moves']
        require(type(moves) is list and len(moves) == data['beats'])
        for beat, options in enumerate(moves):
            require(type(options) is list and 1 <= len(options) <= MAX_MOVES)
            require(len({item['id'] for item in options}) == len(options))
            moves[beat] = [_validate_move(item) for item in options]
        principle = data['principle']
        require(principle in ('EARLY', 'QUIET'))
        return {'action': 'issue', 'ticket': event['ticket'],
                'input': {'hall': hall, 'curtain': data['curtain'], 'panel': data['panel'],
                          'W': data['W'], 'ceiling': ceiling, 'states': states,
                          'moves': moves, 'beats': data['beats'], 'principle': principle}}
    if kind == 'reading':
        obj(event, ('action', 'ticket', 'event', 'input'))
        identity(event['event'])
        obj(data, ('beat', 'move', 'energy'))
        integer(data['beat'], 0, MAX_BEATS - 1)
        identity(data['move'])
        energy = data['energy']
        if type(energy) is int:
            integer(energy, 0, 100)
        else:
            require(type(energy) is str and _RATIONAL.fullmatch(energy))
            energy = wire(Fraction(energy))
            require(0 <= Fraction(energy) <= 100)
        return {'action': 'reading', 'ticket': event['ticket'], 'event': event['event'],
                'input': {'beat': data['beat'], 'move': data['move'], 'energy': energy}}
    raise Problem('INVALID_INPUT')


# --- physical simulation ---------------------------------------------------

def _routes_and_config(spec):
    _, routes = geometry.snapshot(spec['hall'], {'f': spec['curtain'], 'panel': spec['panel']}, None)
    config = {'capacity': {'Z1': 0, 'Z2': 0},
              'limits': {zone: {band: {'min': 0, 'max': 100} for band in BANDS}
                         for zone in ('Z1', 'Z2')},
              'W': spec['W'], 'k': {band: 0 for band in BANDS}}
    occupancy = {'area': spec['curtain'], 'counts': {'Z1': 0, 'Z2': 0}}
    return routes, config, occupancy


def simulate(spec, amplifiers, move):
    """Advance one possible amplifier history through one beat.

    Reset is judged before cooling; emission uses the current profile; a new
    end-of-beat lock affects only the next beat.  Returns the Z1 low-band
    energy (exact Fraction) and the next beat-start amplifier state.
    """
    routes, config, occupancy = _routes_and_config(spec)
    previous = deepcopy(amplifiers)
    prepared = drive.prepare(previous, {
        'health': {source: 'KEEP' for source in SOURCES},
        'reset': move['reset']})
    sources, bands = drive.account(move['profile'], prepared)
    measure = field.measure(config, occupancy, routes, bands, False)
    energy = measure['seat'][('Z1', 'low')]['E']
    after = {source: {'Q_after': sources[source]['Q_after'],
                      'fault': sources[source]['fault'],
                      'locked_after': sources[source]['locked_after']}
             for source in SOURCES}
    return energy, after


def _amp_key(amplifiers):
    return tuple((source, amplifiers[source]['Q_after'], amplifiers[source]['fault'],
                  amplifiers[source]['locked_after']) for source in SOURCES)


def _is_mute(move):
    return all(move['profile'][source][band]['r'] == 0
               for source in SOURCES for band in BANDS)


# --- adaptive policy planning ----------------------------------------------

def _solve(spec, candidates, beat, prefix, opening):
    """Return a policy node, or ``None`` when no realizable policy remains.

    ``candidates`` maps state id to ``(cause, amplifiers)`` for the states
    still consistent with every reading received so far.  ``prefix`` counts
    consecutive silent moves on the path into this node; ``opening`` is True
    while no sounding move has yet occurred, so the count freezes at the
    first audible trial rather than being reset by later silence.
    """
    ceiling = Fraction(spec['ceiling'])
    if len({cause for cause, _ in candidates.values()}) == 1:
        cause = next(iter(candidates.values()))[0]
        return {'kind': 'leaf', 'cause': cause,
                'vector': {cause: beat}, 'prefix': prefix,
                'candidates': sorted(candidates)}

    if beat >= spec['beats']:
        return None
    best = None
    for move in spec['moves'][beat]:
        groups, safe = {}, True
        for state_id, (cause, amplifiers) in candidates.items():
            energy, after = simulate(spec, amplifiers, move)
            if energy > ceiling:
                safe = False
                break
            groups.setdefault(wire(energy), []).append(
                (state_id, cause, after))
        if not safe:
            continue
        branches, merged = {}, False
        silent = _is_mute(move)
        next_prefix = prefix + 1 if opening and silent else prefix
        for reading, rows in sorted(groups.items(), key=lambda item: Fraction(item[0])):
            merged_states = {}
            for state_id, cause, after in rows:
                key = _amp_key(after)
                if key in merged_states and merged_states[key] != cause:
                    # Two different causes now share one amplifier state and
                    # one reading history: this ticket can never split them.
                    merged = True
                    break
                merged_states[key] = cause
            if merged:
                break
            sub = {state_id: (cause, after) for state_id, cause, after in rows}
            node = _solve(spec, sub, beat + 1, next_prefix,
                          opening and silent)
            if node is None:
                merged = True
                break
            branches[reading] = node
        if merged:
            continue
        vector = {}
        for node in branches.values():
            for cause, value in node['vector'].items():
                vector[cause] = max(vector.get(cause, -1), value)
        node = {'kind': 'decision', 'beat': beat, 'move': move['id'],
                'branches': branches, 'vector': vector, 'prefix': prefix}
        if best is None or _rank(node, spec['principle']) < _rank(best, spec['principle']):
            best = node
    return best


def _rank(node, principle):
    # Deterministic, history-independent tie breaking: same reading history
    # always recommends the same next move.  The silent opening achieved by a
    # policy is the prefix carried on its leaves, not the root's own prefix.
    confirm = tuple(sorted(node['vector'].values()))
    keys = _node_keys(node)
    opening = _leading_silent(node)
    if principle == 'EARLY':
        # Fastest unique confirmation first; quiet opening breaks ties.
        return 0, confirm, -opening, keys
    # Longest shared silent opening first; confirmation speed breaks ties.
    return 1, -opening, confirm, keys


def _node_keys(node):
    if node['kind'] == 'leaf':
        return ()
    return (node['move'],) + tuple(
        (reading, _node_keys(child)) for reading, child in sorted(node['branches'].items()))


def plan(spec):
    """Issue a ticket plan or raise ``NO_FEASIBLE_POLICY``."""
    candidates = {item['id']: (item['cause'], deepcopy(item['amplifiers']))
                  for item in spec['states']}
    node = _solve(spec, candidates, 0, 0, True)
    if node is None:
        raise Problem('NO_FEASIBLE_POLICY')
    return node


def _render_node(node):
    if node['kind'] == 'leaf':
        return {'kind': 'leaf', 'cause': node['cause'],
                'states': node['candidates']}
    return {'kind': 'decision', 'beat': node['beat'], 'move': node['move'],
            'branches': {str(reading): _render_node(child)
                         for reading, child in sorted(node['branches'].items())}}


def _leading_silent(node):
    """Consecutive silent moves from the ticket opening until first sound.

    Every path through a policy shares the same opening, so the prefix
    carried on any leaf states it; take the maximum over the tree.
    """
    if node['kind'] == 'leaf':
        return node['prefix']
    return max(_leading_silent(child) for child in node['branches'].values())


def issue_receipt(spec, node):
    return {'ticket': spec['ticket'], 'status': 'ISSUED',
            'principle': spec['principle'], 'beats': spec['beats'],
            'ceiling': spec['ceiling'],
            'confirmation': {'beat': node['vector'],
                             'leading_silent_beats': _leading_silent(node)},
            'policy': _render_node(node)}


# --- running readings against the issued policy ----------------------------

def advance(spec, record, reading):
    """Validate and apply one exact Z1 low-band reading to an open ticket."""
    node = record['node']
    if node['kind'] == 'leaf':
        raise Problem('TICKET_COMPLETE')
    if reading['beat'] != node['beat']:
        raise Problem('BEAT_MISMATCH')
    if reading['move'] != node['move']:
        raise Problem('MOVE_MISMATCH')
    canonical = wire(Fraction(reading['energy']))
    # Policy trees persist as JSON, whose object keys are always text.
    branch = node['branches'].get(str(canonical))
    if branch is None:
        raise Problem('READING_IMPOSSIBLE')
    candidates = {}
    for state_id, (cause, amplifiers) in record['candidates'].items():
        energy, after = simulate(spec, amplifiers,
                                 next(move for move in spec['moves'][node['beat']]
                                      if move['id'] == node['move']))
        if energy == Fraction(canonical):
            candidates[state_id] = (cause, after)
    return branch, candidates


# --- persistence -----------------------------------------------------------

DIAG_TABLES = (
    '''CREATE TABLE IF NOT EXISTS diag_ticket (
    id TEXT PRIMARY KEY, spec TEXT NOT NULL, policy TEXT NOT NULL,
    principle TEXT NOT NULL, status TEXT NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS diag_reading (
    ticket TEXT NOT NULL REFERENCES diag_ticket(id), event_id TEXT NOT NULL,
    beat INTEGER NOT NULL, move TEXT NOT NULL, energy TEXT NOT NULL,
    request TEXT NOT NULL, receipt TEXT NOT NULL,
    PRIMARY KEY(ticket, event_id))''',
)


def ensure_tables(db):
    # DDL opens an implicit transaction under deferred mode; commit it so the
    # following business transaction always starts from autocommit.  CREATE IF
    # NOT EXISTS makes repeated calls idempotent.
    for statement in DIAG_TABLES:
        db.execute(statement)
    db.commit()


def issue(db, event):
    ensure_tables(db)
    spec = {'ticket': event['ticket'], **event['input']}
    db.execute('BEGIN IMMEDIATE')
    try:
        if db.execute('SELECT 1 FROM diag_ticket WHERE id=?', (spec['ticket'],)).fetchone():
            raise Problem('TICKET_EXISTS')
        node = plan(spec)
        receipt = issue_receipt(spec, node)
        db.execute('INSERT INTO diag_ticket VALUES (?,?,?,?,?)',
                   (spec['ticket'], dump(spec), dump(node), spec['principle'], 'OPEN'))
        db.commit()
        return receipt
    except BaseException:
        db.rollback()
        raise


def submit_reading(db, event):
    ensure_tables(db)
    db.execute('BEGIN IMMEDIATE')
    try:
        row = db.execute('SELECT spec, policy, status FROM diag_ticket WHERE id=?',
                         (event['ticket'],)).fetchone()
        if row is None:
            raise Problem('TICKET_NOT_FOUND')
        spec, node, status = json.loads(row[0]), json.loads(row[1]), row[2]
        request = dump(event)
        existing = db.execute(
            'SELECT request, receipt FROM diag_reading WHERE ticket=? AND event_id=?',
            (event['ticket'], event['event'])).fetchone()
        if existing is not None:
            if existing[0] != request:
                raise Problem('EVENT_CONFLICT')
            return json.loads(existing[1])
        # Replay the committed history so the live candidates match the
        # readings already taken; the stored history itself never changes.
        record = {'node': node,
                  'candidates': {item['id']: (item['cause'], deepcopy(item['amplifiers']))
                                 for item in spec['states']}}
        for beat, move, energy in db.execute(
                'SELECT beat,move,energy FROM diag_reading WHERE ticket=? ORDER BY beat',
                (event['ticket'],)):
            record['node'], record['candidates'] = advance(
                spec, record, {'beat': beat, 'move': move, 'energy': energy})
            node = record['node']
        reading = event['input']
        next_node, candidates = advance(spec, record, reading)
        receipt = {'ticket': event['ticket'], 'event': event['event'],
                   'beat': reading['beat'], 'move': reading['move'],
                   'energy': reading['energy'],
                   'status': 'CONFIRMED' if next_node['kind'] == 'leaf' else 'OPEN',
                   'remaining_causes': sorted({cause for cause, _ in candidates.values()})}
        if next_node['kind'] == 'leaf':
            receipt['cause'] = next_node['cause']
        db.execute('INSERT INTO diag_reading VALUES (?,?,?,?,?,?,?)',
                   (event['ticket'], event['event'], reading['beat'], reading['move'],
                    reading['energy'], request, dump(receipt)))
        if next_node['kind'] == 'leaf':
            db.execute("UPDATE diag_ticket SET status='CONFIRMED' WHERE id=?", (event['ticket'],))
        db.commit()
        return receipt
    except BaseException:
        db.rollback()
        raise


def query(db, ticket):
    identity(ticket)
    # Read-only access: create nothing; a missing table means no tickets.
    if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='diag_ticket'").fetchone():
        raise Problem('TICKET_NOT_FOUND')
    row = db.execute('SELECT spec, policy, principle, status FROM diag_ticket WHERE id=?',
                     (ticket,)).fetchone()
    if row is None:
        raise Problem('TICKET_NOT_FOUND')
    spec, node, principle, status = json.loads(row[0]), json.loads(row[1]), row[2], row[3]
    history = [{'beat': beat, 'move': move, 'energy': energy}
               for beat, move, energy in db.execute(
                   'SELECT beat,move,energy FROM diag_reading WHERE ticket=? ORDER BY beat',
                   (ticket,))]
    return {'ticket': ticket, 'status': status, 'principle': principle,
            'beats': spec['beats'], 'ceiling': spec['ceiling'],
            'readings': history, 'remaining_causes': _remaining(node, history),
            'policy': _render_node(node)}


def _remaining(node, history):
    for reading in history:
        if node['kind'] == 'leaf':
            break
        node = node['branches'][str(wire(Fraction(reading['energy'])))]
    if node['kind'] == 'leaf':
        return [node['cause']]
    return sorted({cause for child in node['branches'].values()
                   for cause in child['vector']})


def process(db, event):
    """Validate and dispatch a raw loaded event to issue or reading handling."""
    event = validate(event)
    if event['action'] == 'issue':
        return issue(db, event)
    return submit_reading(db, event)
