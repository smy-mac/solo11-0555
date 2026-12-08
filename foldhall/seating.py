"""Optional personal-exposure seating for the joint ``run`` bench.

A seating-enabled ``run`` scene numbers at most four real listeners at
creation and gives each one a low-band exposure cap summed over the current
beat and the previous two beat numbers.  Every seating report lists the
listeners present on the beat and the zones each of them may occupy; it may
also carry a rehearsal sheet for the next at most two beats, each entry
giving attendance, allowed zones and the complete bench conditions
(curtain, panel, mic, health, reset and the instructor-supplied KEEP/SET
profile action).

The planner enumerates every legal assignment for the whole segment, runs
the same drive thermal ledger and field synthesis as the committed beat
(so faults, thermal locks and two-source cancellation are all respected),
attributes the exact synthesized zone low-band energy to the person seated
there, and keeps only segments whose per-person three-beat windows stay at
or below the cap (equality accepted).  A deterministic, fully repeatable
ranking picks the confirmed current seating; the adopted future sheet is
stored as evidence but never books future doses.  A segment that cannot be
scheduled raises :class:`Problem` with ``SEATING_INFEASIBLE`` before any
row is written, so the previous seating, personal ledger, revision and
pending tick all remain untouched and the same event id may be corrected
and resubmitted.
"""
import json
from fractions import Fraction
from itertools import product

from . import drive, field, geometry
from .input import (SOURCES, ZONES, Problem, identity, integer, obj,
                    profile as validate_profile, rational, require, wire)

MAX_PEOPLE = 4
MAX_FUTURE_BEATS = 2
WINDOW_BEATS = 3

# Repeatable recommendation basis.  Feasibility is always a hard whole
# segment constraint; among feasible segments we first protect the weakest
# end-of-segment window margin (maximin), then defer seat changes so the
# current (the only beat being confirmed now) keeps the booked seating when
# the whole sheet still fits, and finally fall back to canonical id order.
BASIS = 'MAXIMIN_MARGIN_THEN_DEFER_MOVE'
BASIS_RULE = ('整段逐拍满足各人三拍低带窗口上限后，先最大化段末各人最小余量；'
              '再优先保留本拍已入账座次（尽量晚换座）；最后按人员、座区 ID 字典序确定。')

_CREATE_PEOPLE_KEYS = ('people', 'members', 'audience', 'persons', 'list')
_PERSON_ID_KEYS = ('id', 'pid', 'person_id', 'code', 'number')
_PERSON_LIMIT_KEYS = ('limit', 'cap', 'max', 'bound', 'ceiling', 'quota', 'allowance')
_REPORT_PRESENT_KEYS = ('present', 'attendance', 'attendees', 'arrived', 'arrivals',
                        'cast', 'people', 'roster')
_REPORT_ALLOWED_KEYS = ('allowed', 'zones', 'regions', 'seat_zones', 'places', 'permitted')
_REPORT_FUTURE_KEYS = ('future', 'plan', 'upcoming', 'rehearsal', 'schedule', 'sheet',
                       'next_beats', 'ahead')
_FUTURE_COND_KEYS = ('conditions', 'condition', 'work', 'input', 'tick', 'operation',
                     'operations', 'bench')
CONDITION_KEYS = ('f', 'panel', 'mic', 'health', 'reset', 'profile_action')


def _first(mapping, keys):
    for key in keys:
        if key in mapping:
            return mapping[key]
    return None


def _parse_limit(value):
    # Same exact rational grammar as the other bench limits; caps are sums of
    # synthesized energies and may be fractional even though the narrative
    # fixture uses integral caps.
    return rational(value, 1000)


def parse_config(block):
    """Validate the optional create-time ``seating`` block.

    Returns the canonical JSON-safe config ``{'people': [...]}`` where each
    person is ``{'id': str, 'limit': int|str, optional 'name': str}``.
    """
    require(type(block) is dict)
    raw_people = _first(block, _CREATE_PEOPLE_KEYS)
    if type(raw_people) is dict:
        # Also accept an id-keyed roster mapping: {"jia": {"limit": 8}} or
        # the shorthand {"jia": 8}.
        raw_people = [dict(item if type(item) is dict else {'limit': item}, id=pid)
                      for pid, item in raw_people.items()]
    require(type(raw_people) is list and 1 <= len(raw_people) <= MAX_PEOPLE)
    people, seen = [], set()
    for item in raw_people:
        require(type(item) is dict)
        pid = _first(item, _PERSON_ID_KEYS)
        identity(pid)
        require(pid not in seen)
        seen.add(pid)
        limit = _first(item, _PERSON_LIMIT_KEYS)
        require(limit is not None)
        person = {'id': pid, 'limit': _parse_limit(limit)}
        name = item.get('name')
        if name is not None:
            require(type(name) is str and 1 <= len(name) <= 32)
            person['name'] = name
        people.append(person)
    return {'people': people}


def parse_conditions(item):
    """Validate one complete run-tick operating condition sheet."""
    require(type(item) is dict)
    obj(item, CONDITION_KEYS)
    integer(item['f'], 0, 2)
    require(type(item['panel']) is bool)
    require(type(item['mic']) is bool)
    health = item['health']
    require(type(health) is dict and set(health) == set(SOURCES))
    for source in SOURCES:
        require(type(health[source]) is str and health[source] in ('KEEP', 'FAIL', 'REPAIR'))
    reset = item['reset']
    require(type(reset) is dict and set(reset) == set(SOURCES))
    for source in SOURCES:
        require(type(reset[source]) is bool)
    action = item['profile_action']
    require(type(action) is dict)
    kind = action.get('kind')
    require(kind in ('KEEP', 'SET'))
    if kind == 'KEEP':
        obj(action, ('kind',))
    else:
        obj(action, ('kind', 'profile'))
        validate_profile(action['profile'])
    return {key: item[key] for key in CONDITION_KEYS}


def _parse_zone_list(value):
    if type(value) is str:
        value = [value]
    require(type(value) is list and 1 <= len(value) <= len(ZONES))
    zones = []
    for zone in value:
        require(type(zone) is str and zone in ZONES)
        require(zone not in zones)
        zones.append(zone)
    return zones


def _parse_allowed(value, present):
    # Canonical form is {person_id: [zones...]}; also accept a list of
    # {'id': ..., 'zones': [...]} records for caller convenience.
    if type(value) is list:
        mapping_value = {}
        for record in value:
            require(type(record) is dict)
            pid = _first(record, _PERSON_ID_KEYS)
            identity(pid)
            mapping_value[pid] = _parse_zone_list(
                _first(record, _REPORT_ALLOWED_KEYS) or record.get('zone'))
        value = mapping_value
    require(type(value) is dict)
    allowed = {}
    for pid, zones in value.items():
        identity(pid)
        allowed[pid] = _parse_zone_list(zones)
    for pid in present:
        require(pid in allowed and allowed[pid])
    return {pid: allowed[pid] for pid in present}


def _parse_present(value):
    require(type(value) is list and len(value) <= MAX_PEOPLE)
    present = []
    for pid in value:
        identity(pid)
        require(pid not in present)
        present.append(pid)
    return present


def _parse_attendance(block):
    """Return canonical ``(present_ids, {pid: [zones]})`` for a report beat.

    Canonical wire form is separate ``present`` id list and ``allowed`` map;
    also accept an inline record list ``[{"id": ..., "zones": [...]}]``.
    """
    raw_present = _first(block, _REPORT_PRESENT_KEYS)
    if type(raw_present) is list and raw_present and all(type(item) is dict for item in raw_present):
        present, inline = [], {}
        for record in raw_present:
            pid = _first(record, _PERSON_ID_KEYS)
            identity(pid)
            require(pid not in present)
            present.append(pid)
            zones = _first(record, _REPORT_ALLOWED_KEYS)
            if zones is None:
                zones = record.get('zone')
            if zones is not None:
                inline[pid] = _parse_zone_list(zones)
        allowed_raw = _first(block, _REPORT_ALLOWED_KEYS)
        if allowed_raw is not None:
            return present, _parse_allowed(allowed_raw, present)
        require(all(pid in inline for pid in present))
        return present, {pid: inline[pid] for pid in present}
    present = _parse_present(raw_present)
    allowed_raw = _first(block, _REPORT_ALLOWED_KEYS)
    require(allowed_raw is not None)
    return present, _parse_allowed(allowed_raw, present)


def _parse_future_item(item):
    require(type(item) is dict)
    present, allowed = _parse_attendance(item)
    conditions_raw = _first(item, _FUTURE_COND_KEYS)
    if conditions_raw is None:
        # Flat future entry: the operating fields sit beside the seating
        # constraints.
        conditions_raw = {key: item[key] for key in CONDITION_KEYS if key in item}
    conditions = parse_conditions(conditions_raw)
    return {'present': present, 'allowed': allowed, 'conditions': conditions}


def parse_report(block):
    """Validate a tick ``seating`` block structurally (config ids checked later)."""
    require(type(block) is dict)
    present, allowed = _parse_attendance(block)
    raw_future = _first(block, _REPORT_FUTURE_KEYS) or []
    require(type(raw_future) is list and len(raw_future) <= MAX_FUTURE_BEATS)
    future = [_parse_future_item(item) for item in raw_future]
    return {'present': present, 'allowed': allowed, 'future': future}


def check_config_references(config, report):
    """Cross-check report person ids against the creation-time roster."""
    roster = {person['id'] for person in config['seating']['people']}
    for pid in report['present']:
        require(pid in roster)
    for item in report['future']:
        for pid in item['present']:
            require(pid in roster)


# --- committed ledger -------------------------------------------------------

def person_caps(config):
    return {person['id']: Fraction(person['limit'])
            for person in config['seating']['people']}


def load_ledger(db, scene):
    """Read confirmed seating rows: exact dose by beat and last booked zone."""
    doses = {}
    last_zone = {}
    rows = db.execute(
        'SELECT revision, person, data FROM seating WHERE scene=? '
        'ORDER BY revision ASC, person ASC', (scene,)).fetchall()
    for _revision, person, data_text in rows:
        row = json.loads(data_text)
        doses.setdefault(person, {})[row['beat']] = Fraction(row['dose'])
        last_zone[person] = row['zone']
    return {'doses': doses, 'last_zone': last_zone}


def window_sum(ledger_doses, person, beat, segment_doses, segment_index, spec_beats):
    """Sum doses for beat numbers ``beat-2..beat``.

    ``segment_doses`` holds the candidate dose maps of every segment beat;
    only segment indices up to ``segment_index`` are considered.  Committed
    doses for beat numbers before the current beat come from the ledger;
    absent beats simply contribute zero.
    """
    total = Fraction(0)
    window = {beat - 2, beat - 1, beat}
    for beat_number, dose in ledger_doses.get(person, {}).items():
        if beat_number in window and beat_number < spec_beats[0]:
            total += dose
    for index in range(segment_index + 1):
        segment_beat = spec_beats[index]
        if segment_beat in window:
            dose_map = segment_doses[index]
            if person in dose_map:
                total += dose_map[person]
    return total


# --- physical trial per segment beat ---------------------------------------

def simulate_beat(config, spec, profile_in, amp_in):
    """Advance one segment beat through the production drive/field rules.

    The synthesized zone energies are independent of the assignment (the
    occupancy only enters the absorption tail through the total seated
    count, which equals the attendance size for every legal assignment), so
    the physical chain is simulated once per sheet beat and assignments are
    attributed afterwards.
    """
    conditions = spec['conditions']
    _position, routes = geometry.snapshot(
        config, {'f': conditions['f'], 'panel': conditions['panel']}, None)
    prepared = drive.prepare(amp_in, {
        'health': conditions['health'], 'reset': conditions['reset']})
    action = conditions['profile_action']
    profile = profile_in if action['kind'] == 'KEEP' else action['profile']
    sources, bands = drive.account(profile, prepared)
    # Neutral counts with the correct total: A=(area+seated)/2 only uses the
    # sum of zone counts.
    occupancy = {'area': conditions['f'],
                 'counts': {zone: (len(spec['present']) if zone == ZONES[0] else 0)
                            for zone in ZONES}}
    measure = field.measure(config, occupancy, routes, bands, conditions['mic'])
    amp_after = {source: {'Q_after': sources[source]['Q_after'],
                          'fault': sources[source]['fault'],
                          'locked_after': sources[source]['locked_after']}
                 for source in SOURCES}
    return {'routes': routes, 'sources': sources, 'bands': bands,
            'profile': profile, 'amp_after': amp_after,
            'zone_low': {zone: measure['seat'][(zone, 'low')]['E'] for zone in ZONES},
            'release': measure['release'][()]}


def assignment_options(spec, capacity):
    """All legal person->zone assignments for one beat (allowed + capacity)."""
    options = []
    assignment = {}
    counts = {zone: 0 for zone in ZONES}

    def visit(index):
        if index == len(spec['present']):
            options.append(dict(assignment))
            return
        person = spec['present'][index]
        for zone in spec['allowed'][person]:
            if counts[zone] >= capacity[zone]:
                continue
            counts[zone] += 1
            assignment[person] = zone
            visit(index + 1)
            del assignment[person]
            counts[zone] -= 1

    visit(0)
    return options


def _sequence_canonical(sequence):
    return tuple(tuple(sorted(assignment.items())) for assignment in sequence)


def build_specs(beat, current_conditions, report):
    specs = [{'beat': beat, 'present': list(report['present']),
              'allowed': {p: list(z) for p, z in report['allowed'].items()},
              'conditions': current_conditions}]
    for offset, future in enumerate(report['future'], start=1):
        specs.append({'beat': beat + offset, 'present': list(future['present']),
                      'allowed': {p: list(z) for p, z in future['allowed'].items()},
                      'conditions': future['conditions']})
    return specs


def search_segments(config, beat, current_conditions, report, ledger,
                    prev_amps, current_profile):
    """Run the read-only whole-segment trial.

    Returns a context dict with the physical chain and every feasible
    ``(sequence, windows)`` pair.  Raises ``SEATING_INFEASIBLE`` with the
    best violation evidence when no complete segment fits.  This is the same
    engine the confirmed beat uses; calling it directly never writes a dose.
    """
    check_config_references(config, report)
    people = config['seating']['people']
    caps = {person['id']: Fraction(person['limit']) for person in people}
    specs = build_specs(beat, current_conditions, report)
    spec_beats = [spec['beat'] for spec in specs]

    # One deterministic physical chain for the fixed instructor sheet.
    chain = []
    amp_in = {source: dict(prev_amps[source]) for source in SOURCES}
    profile_in = current_profile
    for spec in specs:
        trial = simulate_beat(config, spec, profile_in, amp_in)
        chain.append(trial)
        amp_in = trial['amp_after']
        profile_in = trial['profile']

    options_per_beat = [assignment_options(spec, config['capacity']) for spec in specs]
    if any(not options for options in options_per_beat):
        empty_index = next(i for i, options in enumerate(options_per_beat) if not options)
        raise Problem('SEATING_INFEASIBLE', {
            'beat': beat, 'reason': 'NO_LEGAL_ASSIGNMENT',
            'empty_beat': spec_beats[empty_index], 'checked_sequences': 0})

    all_sequences = list(product(*options_per_beat))
    feasible = []
    best_bad = None
    for sequence in all_sequences:
        segment_doses = []
        for j, spec in enumerate(specs):
            assignment = sequence[j]
            segment_doses.append({
                person: chain[j]['zone_low'][assignment[person]]
                for person in spec['present']})
        windows = {person: [] for person in caps}
        violations = []
        max_excess = Fraction(0)
        for j, spec in enumerate(specs):
            for person in caps:
                total = window_sum(ledger['doses'], person, spec['beat'],
                                   segment_doses, j, spec_beats)
                windows[person].append(total)
                if total > caps[person]:
                    excess = total - caps[person]
                    max_excess = max(max_excess, excess)
                    violations.append({'beat': spec['beat'], 'person': person,
                                       'window': wire(total), 'limit': wire(caps[person]),
                                       'excess': wire(excess)})
        if not violations:
            feasible.append((sequence, windows))
        else:
            key = (max_excess, _sequence_canonical(sequence))
            if best_bad is None or key < best_bad[0]:
                best_bad = (key, violations, sequence)

    if not feasible:
        _key, violations, _sequence = best_bad
        raise Problem('SEATING_INFEASIBLE', {
            'beat': beat, 'reason': 'PERSONAL_LIMIT_EXCEEDED',
            'checked_sequences': len(all_sequences),
            'violations': sorted(violations, key=lambda v: (v['beat'], v['person']))[:12]})

    return {'people': people, 'caps': caps, 'specs': specs, 'spec_beats': spec_beats,
            'chain': chain, 'feasible': feasible, 'checked': len(all_sequences)}


def rank_sequence(context, item, ledger):
    """Deterministic, fully repeatable recommendation key (smaller wins)."""
    specs, caps = context['specs'], context['caps']
    sequence, windows = item
    end = len(specs) - 1
    end_margins = {person: caps[person] - windows[person][end] for person in caps}
    min_margin = min(end_margins.values())
    current_assignment = sequence[0]
    current_changes = sum(
        1 for person in specs[0]['present']
        if person in ledger['last_zone']
        and current_assignment[person] != ledger['last_zone'][person])
    reference = dict(ledger['last_zone'])
    total_changes = 0
    for j, spec in enumerate(specs):
        for person in spec['present']:
            zone = sequence[j][person]
            if person in reference and zone != reference[person]:
                total_changes += 1
            reference[person] = zone
    return (-min_margin, current_changes, total_changes,
            _sequence_canonical(sequence))


def plan_segment(config, beat, current_conditions, report, ledger,
                 prev_amps, current_profile):
    """Enumerate, rank and render the adopted plan for a seating report.

    Returns the JSON-safe adopted plan snapshot.  Raises
    ``Problem('SEATING_INFEASIBLE', detail)`` when no complete segment fits.
    """
    context = search_segments(config, beat, current_conditions, report, ledger,
                              prev_amps, current_profile)
    sequence, windows = min(
        context['feasible'], key=lambda item: rank_sequence(context, item, ledger))
    return _render_plan(config, context['people'], context['caps'], context['specs'],
                        context['chain'], sequence, windows,
                        len(context['feasible']), context['checked'])


def _render_plan(config, people, caps, specs, chain, sequence, windows,
                  feasible_count, checked_count):
    segment = []
    for j, spec in enumerate(specs):
        assignment = dict(sorted(sequence[j].items()))
        counts = {zone: sum(1 for zone_here in assignment.values() if zone_here == zone)
                  for zone in ZONES}
        doses = {person: wire(chain[j]['zone_low'][assignment[person]])
                 for person in spec['present']}
        beat_windows = {person: wire(windows[person][j]) for person in caps}
        beat_margins = {person: wire(caps[person] - windows[person][j]) for person in caps}
        segment.append({
            'beat': spec['beat'],
            'present': list(spec['present']),
            'allowed': {p: list(z) for p, z in spec['allowed'].items()},
            'assignment': assignment,
            'counts': counts,
            'zone_low': {zone: wire(chain[j]['zone_low'][zone]) for zone in ZONES},
            'doses': doses,
            'windows': beat_windows,
            'margins': beat_margins,
            'release': {'status': chain[j]['release']['status'],
                        'failures': list(chain[j]['release']['failures'])},
            'profile_action': spec['conditions']['profile_action']['kind'],
            'amplifier': chain[j]['amp_after'],
        })
    end_index = len(specs) - 1
    end_margins_f = {person: caps[person] - windows[person][end_index] for person in caps}
    max_end_margin = max(end_margins_f.values())
    reserved_for = sorted(person for person, margin in end_margins_f.items()
                          if margin == max_end_margin)
    current = segment[0]
    snapshot = {
        'kind': 'seating_plan',
        'basis': BASIS,
        'rule': BASIS_RULE,
        'beat': specs[0]['beat'],
        'roster': [{'id': person['id'], 'name': person.get('name'),
                    'limit': wire(caps[person['id']])} for person in people],
        'segment': segment,
        'adopted': {'beat': specs[0]['beat'],
                    'assignment': dict(current['assignment']),
                    'counts': dict(current['counts'])},
        'end_margins': {person: wire(end_margins_f[person]) for person in caps},
        'reserved_for': reserved_for,
        'feasible_sequences': feasible_count,
        'checked_sequences': checked_count,
        'summary': {
            'beat': specs[0]['beat'],
            'assignment': dict(current['assignment']),
            'doses': dict(current['doses']),
            'windows': dict(current['windows']),
            'margins': dict(current['margins']),
            'limits': {person: wire(caps[person]) for person in caps},
            'basis': BASIS,
            'rule': BASIS_RULE,
            'reserved_for': reserved_for,
            'release': current['release']['status'],
            'segment_beats': [spec['beat'] for spec in specs],
        },
    }
    return snapshot


def current_seating_rows(plan, measure, beat, report, ledger, caps):
    """Build the revision-scoped ``seating`` entity rows for the confirmed beat.

    Dose/window are recomputed from the committed synthesis measure so the
    booked ledger and the canonical field accounting cannot drift.  The
    current beat is not in the ledger yet, so the window is the two previous
    beat numbers from the ledger plus this beat's exact dose.
    """
    assignment = plan['adopted']['assignment']
    rows = {}
    for person in report['present']:
        zone = assignment[person]
        dose = measure['seat'][(zone, 'low')]['E']
        history = ledger['doses'].get(person, {})
        total = dose + sum(history.get(beat - offset, Fraction(0)) for offset in (1, 2))
        cap = caps[person]
        require(total <= cap)  # the planner guaranteed this; defensive
        rows[(person,)] = {
            'beat': beat,
            'zone': zone,
            'dose': wire(dose),
            'window': wire(total),
            'cap': wire(cap),
            'margin': wire(cap - total),
            'allowed': list(report['allowed'][person]),
            'name': next((item.get('name') for item in plan['roster']
                          if item['id'] == person), None),
        }
    return rows
