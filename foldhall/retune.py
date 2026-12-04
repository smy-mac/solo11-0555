"""Isolated candidate trials over a single prepared amplifier state."""
from . import drive, field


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
