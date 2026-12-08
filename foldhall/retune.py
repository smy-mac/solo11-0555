"""Candidate trials: single-book RETUNE and two-book JOIN_RETUNE.

The legacy :func:`choose` handles one prepared amplifier state and a small
candidate dictionary exactly as before.  :func:`joint_choose` handles the
two-book joint run: per-entry drive trials and field-independent conditions
are free, while every cross-source sound-field block settlement costs one
cell of the ticket quota.  A block is signed from the exact sum ranges of the
single-source vector sets, so every block verdict can be recomputed from the
tick input and the single-source results.
"""
from fractions import Fraction

from . import drive, field, propagation
from .input import BANDS, SOURCES, ZONES

ZERO_BAND = {'r': 0, 'd': 0}


def choose(action, current, prepared, config, occupancy, routes, mic):
    kind = action['kind']
    if kind != 'RETUNE':
        return action.get('profile', current), {'status': kind}, {}
    candidates = {}
    for name, profile in sorted(action['candidates'].items()):
        sources, bands = drive.account(profile, prepared)
        result = field.measure(config, occupancy, routes, bands, mic)
        failures = list(result['release'][()]['failures'])
        for (source, band), row in bands.items():
            if row['r'] and (prepared[source]['fault'] or prepared[source]['locked']):
                failures.append(f'DISABLED_REQUEST:{source}:{band}')
            if 'CLIPPED' in row['status']:
                failures.append(f'CLIPPED:{source}:{band}')
        failures.extend(f'NEW_THERMAL_LOCK:{s}' for s, row in sources.items() if row['new_lock'])
        candidates[name,] = {'power': sum(row['P'] for row in sources.values()),
                            'failures': failures, 'eligible': not failures, 'profile': profile,
                            'source': sources, 'band': {'/'.join(key): row for key, row in bands.items()},
                            'criteria': {table: {'/'.join(key): row for key, row in result[table].items()}
                                         for table in ('seat', 'tail', 'loop', 'gate')}}
    eligible = [(row['power'], name) for (name,), row in candidates.items() if row['eligible']]
    if not eligible:
        return current, {'status': 'NO_FEASIBLE_PROFILE'}, candidates
    _, name = min(eligible)
    return action['candidates'][name], {'status': 'SELECTED', 'candidate': name}, candidates


# ---------------------------------------------------------------------------
# Two-book joint retune
# ---------------------------------------------------------------------------

def _half_profile(source, entry):
    quiet = {band: dict(ZERO_BAND) for band in BANDS}
    return {name: {band: dict(entry[band]) for band in BANDS} if name == source else quiet
            for name in SOURCES}


def _trial_entry(source, entry_id, entry, prepared, config, occupancy, routes, mic):
    """Free per-entry drive trial over the frozen tick-start state.

    Entry eligibility covers only profile-independent drive-side conditions
    (disabled requests, clipping, new thermal locks).  Seat, tail and loop
    judgments are field evidence kept for the cross-source block settlement;
    an entry that is quiet on its own can still be part of a usable pair.
    """
    profile = _half_profile(source, entry)
    sources, bands = drive.account(profile, prepared)
    result = field.measure(config, occupancy, routes, bands, mic)
    failures = []
    for (name, band), row in bands.items():
        if row['r'] and (prepared[name]['fault'] or prepared[name]['locked']):
            failures.append(f'DISABLED_REQUEST:{name}:{band}')
        if 'CLIPPED' in row['status']:
            failures.append(f'CLIPPED:{name}:{band}')
    failures.extend(f'NEW_THERMAL_LOCK:{name}' for name, row in sources.items() if row['new_lock'])
    seat = {key: tuple(result['seat'][key]['vector']) for key in result['seat']}
    microphone = {key: tuple(result['loop'][key]['vector']) for key in result['loop']}
    return {
        'source': source, 'entry_id': entry_id, 'entry': entry,
        'eligible': not failures, 'failures': failures,
        'power': sum(row['P'] for row in sources.values()),
        'source_rows': sources, 'band_rows': bands,
        'seat': seat, 'mic': microphone,
        'criteria': {table: {'/'.join(key): row for key, row in result[table].items()}
                     for table in ('seat', 'tail', 'loop', 'gate')},
        'signature': (tuple(sorted(seat.items())), tuple(sorted(microphone.items()))),
    }


def _verify_block(group_a, group_b, config, tail_ok, mic_requested):
    """Settle one cross-source block from exact vector sum ranges.

    Returns ``(verdict, basis)`` where verdict is ``USABLE``, ``EXCLUDED`` or
    ``OPEN`` (insufficient proof).  The basis carries every bound behind the
    verdict so the block can be recomputed from tick inputs.
    """
    basis = {'seat': {}, 'loop': {}}
    undecided = False
    hard_fail = not tail_ok
    for zone in ZONES:
        for band in BANDS:
            av = group_a['seat'][zone, band]
            bv = group_b['seat'][zone, band]
            energies = sorted({propagation.energy((x[0] + y[0], x[1] + y[1]))
                               for x in av for y in bv})
            lo, hi = energies[0], energies[-1]
            limits = config['limits'][zone][band]
            minimum, maximum = Fraction(limits['min']), Fraction(limits['max'])
            if hi < minimum or lo > maximum:
                status = 'FAIL'
                hard_fail = True
            elif lo >= minimum and hi <= maximum:
                status = 'PASS'
            else:
                status = 'MIXED'
                undecided = True
            basis['seat'][f'{zone}:{band}'] = {
                'a_vectors': sorted(av), 'b_vectors': sorted(bv),
                'E_min': lo, 'E_max': hi, 'limits': limits, 'status': status}
    for band in BANDS:
        av = group_a['mic'][band,]
        bv = group_b['mic'][band,]
        energies = sorted({propagation.energy((x[0] + y[0], x[1] + y[1]))
                           for x in av for y in bv})
        lo, hi = energies[0], energies[-1]
        worst = Fraction(config['k'][band]) ** 2 * hi
        best = Fraction(config['k'][band]) ** 2 * lo
        if not mic_requested:
            # The gate stays OFF: loop stability is recorded but never gates
            # the release, so it cannot constrain the block verdict.
            status = 'GATE_OFF'
        elif best >= 1:
            status = 'FAIL'
            hard_fail = True
        elif worst < 1:
            status = 'PASS'
        else:
            status = 'MIXED'
            undecided = True
        basis['loop'][band] = {'a_vectors': sorted(av), 'b_vectors': sorted(bv),
                               'L2_min': best, 'L2_max': worst, 'status': status}
    if hard_fail:
        verdict = 'EXCLUDED'
    elif undecided:
        verdict = 'OPEN'
    else:
        verdict = 'USABLE'
    return verdict, basis


def _build_groups(side, trials):
    """Leaf groups: entries sharing every seat and microphone vector."""
    leaves = {}
    for trial in trials:
        leaves.setdefault(trial['signature'], []).append(trial)
    groups = []
    for index, (signature, members) in enumerate(sorted(leaves.items(), key=lambda item: item[0])):
        seat, microphone = signature
        groups.append({
            'gid': f'{side}{index}', 'side': side,
            'entry_ids': sorted(t['entry_id'] for t in members),
            'eligible_ids': sorted(t['entry_id'] for t in members if t['eligible']),
            'seat': {key: {sig for sig in {row['seat'][key] for row in members}}
                     for key in members[0]['seat']},
            'mic': {key: {sig for sig in {row['mic'][key] for row in members}}
                    for key in members[0]['mic']},
            'leaf': True,
        })
    return groups


def _merge_groups(groups, opposite, config, tail_ok, mic_requested):
    """Bounded greedy union: merge adjacent leaves while every cross block
    against the other book stays decidable.  Probing is free; only settled
    blocks spend quota.  Probe verdicts are memoized because the same union
    is tested against every opposite group."""
    if len(groups) <= 1:
        return groups
    memo = {}

    def decidable(merged, other):
        key = (tuple(merged['entry_ids']), other['gid'])
        if key not in memo:
            memo[key] = _verify_block(merged, other, config, tail_ok, mic_requested)[0] != 'OPEN'
        return memo[key]

    merged = []
    current = dict(groups[0])
    current['leaf'] = False
    for nxt in groups[1:]:
        candidate = _union(current, nxt)
        if all(decidable(candidate, other) for other in opposite):
            current = candidate
        else:
            merged.append(current)
            current = dict(nxt)
            current['leaf'] = False
    merged.append(current)
    for index, group in enumerate(merged):
        group['gid'] = f"{group['side']}M{index}"
    return merged


def _union(first, second):
    seat = {key: first['seat'][key] | second['seat'][key] for key in first['seat']}
    microphone = {key: first['mic'][key] | second['mic'][key] for key in first['mic']}
    return {'side': first['side'], 'leaf': False,
            'entry_ids': sorted(first['entry_ids'] + second['entry_ids']),
            'eligible_ids': sorted(set(first['eligible_ids']) | set(second['eligible_ids'])),
            'seat': seat, 'mic': microphone}


def _block_rows(groups_a, groups_b, trials_by_id, config, tail_ok, quota, policy, mic_requested):
    """Settle blocks under the chosen search policy, one cell per settlement."""
    power = {side: {t['entry_id']: t['power'] for t in trials_by_id[side]} for side in SOURCES}
    power_a, power_b = power['A'], power['B']
    rows = []
    cells = 0

    def min_power(group_a, group_b):
        return (min(power_a[i] for i in group_a['entry_ids'])
                + min(power_b[j] for j in group_b['entry_ids']))

    def cheapest(group_a, group_b):
        ida = min(group_a['eligible_ids'], key=lambda i: (power_a[i], i))
        idb = min(group_b['eligible_ids'], key=lambda j: (power_b[j], j))
        return ida, idb

    pending = [(ga, gb) for ga in groups_a for gb in groups_b]
    if policy == 'POWER_FIRST':
        pending.sort(key=lambda block: (min_power(*block), block[0]['gid'], block[1]['gid']))
    else:
        pending.sort(key=lambda block: (-len(block[0]['entry_ids']) * len(block[1]['entry_ids']),
                                        min_power(*block), block[0]['gid'], block[1]['gid']))
    selected = None
    for index, (ga, gb) in enumerate(pending):
        pairs = len(ga['entry_ids']) * len(gb['entry_ids'])
        drive_ok = bool(ga['eligible_ids'] and gb['eligible_ids'])
        if not drive_ok:
            rows.append(_ledger_block(ga, gb, pairs, 'EXCLUDED', None, 0,
                                      min_power(ga, gb), reason='DRIVE_ENTRY'))
            continue
        if cells >= quota:
            rows.append(_ledger_block(ga, gb, pairs, 'OPEN', None, 0, min_power(ga, gb),
                                      reason='QUOTA'))
            continue
        verdict, basis = _verify_block(ga, gb, config, tail_ok, mic_requested)
        cells += 1
        row = _ledger_block(ga, gb, pairs, verdict, basis, 1, min_power(ga, gb))
        rows.append(row)
        if verdict == 'USABLE':
            ida, idb = cheapest(ga, gb)
            candidate = (power_a[ida] + power_b[idb], ida, idb)
            if selected is None or candidate < selected:
                selected = candidate
        if policy == 'POWER_FIRST' and selected is not None and cells >= quota:
            # The cheapest proven pair is selected; blocks later in power
            # order stay open because the ticket is out of cells, so whole-book
            # optimality remains unproven.  With remaining cells the loop keeps
            # settling blocks in power order instead of stopping early.
            for leftover_ga, leftover_gb in pending[index + 1:]:
                rows.append(_ledger_block(leftover_ga, leftover_gb,
                                          len(leftover_ga['entry_ids']) * len(leftover_gb['entry_ids']),
                                          'OPEN', None, 0, min_power(leftover_ga, leftover_gb),
                                          reason='UNTRIED'))
            break
    return rows, cells, selected


def _ledger_block(ga, gb, pairs, verdict, basis, cells, power_min, reason=None):
    row = {'block_id': f"{ga['gid']}x{gb['gid']}", 'a_group': ga['gid'], 'b_group': gb['gid'],
           'a_entries': ga['entry_ids'], 'b_entries': gb['entry_ids'], 'pairs': pairs,
           'verdict': verdict, 'cells': cells, 'power_min': power_min}
    if reason:
        row['reason'] = reason
    if basis is not None:
        row['basis'] = basis
    return row


def joint_choose(action, current, prepared, config, occupancy, routes, mic):
    from .input import Problem
    books = action['books']
    quota, policy = action['quota'], action['policy']
    allow_unproven = action['allow_unproven']
    trials = {}
    for side in SOURCES:
        trials[side] = [_trial_entry(side, entry_id, entry, prepared, config,
                                     occupancy, routes, mic)
                        for entry_id, entry in sorted(books[side].items())]
    tail_ok = all(trials['A'][0]['criteria']['tail'][band]['pass'] for band in BANDS)
    groups = {side: _build_groups(side, trials[side]) for side in SOURCES}
    if policy == 'COVERAGE_FIRST':
        groups['A'] = _merge_groups(groups['A'], groups['B'], config, tail_ok, mic)
        groups['B'] = _merge_groups(groups['B'], groups['A'], config, tail_ok, mic)
    block_rows, cells, selected = _block_rows(
        groups['A'], groups['B'], trials, config, tail_ok, quota, policy, mic)
    usable = sum(row['pairs'] for row in block_rows if row['verdict'] == 'USABLE')
    excluded = sum(row['pairs'] for row in block_rows if row['verdict'] == 'EXCLUDED')
    open_pairs = sum(row['pairs'] for row in block_rows if row['verdict'] == 'OPEN')
    total = len(books['A']) * len(books['B'])
    optimal = selected is not None and open_pairs == 0
    summary = {
        'quota': quota, 'cells_used': cells, 'policy': policy,
        'allow_unproven': allow_unproven, 'pairs_total': total,
        'usable_pairs': usable, 'excluded_pairs': excluded, 'open_pairs': open_pairs,
        'optimal': optimal,
        'selected': None if selected is None else list(selected[1:]),
        'selected_power': None if selected is None else selected[0],
    }
    if selected is None:
        code = 'NO_FEASIBLE_PAIR' if open_pairs == 0 else 'QUOTA_EXHAUSTED'
        raise Problem(code, summary)
    if not optimal and not allow_unproven:
        raise Problem('QUOTA_EXHAUSTED', summary)
    ida, idb = selected[1], selected[2]
    profile = {name: dict(current[name]) for name in SOURCES}
    profile['A'] = {band: dict(books['A'][ida][band]) for band in BANDS}
    profile['B'] = {band: dict(books['B'][idb][band]) for band in BANDS}
    decision = {'status': 'JOIN_SELECTED', 'pair': [ida, idb],
                'optimal': optimal, 'cells_used': cells}
    entities = {
        'pair_entry': {(side, t['entry_id']): {
            'source': side, 'entry_id': t['entry_id'], 'entry': t['entry'],
            'eligible': t['eligible'], 'failures': t['failures'], 'power': t['power'],
            'seat': {f'{point}:{band}': list(vector) for (point, band), vector in
                     sorted(t['seat'].items())},
            'mic': {band: list(vector) for (band,), vector in sorted(t['mic'].items())},
        } for side in SOURCES for t in trials[side]},
        'pair_block': {(row['block_id'],): row for row in block_rows},
        'pair_ledger': {(): summary},
    }
    return profile, decision, entities
