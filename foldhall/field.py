"""Audience absorption, seat-band judgments, and release decision."""
from fractions import Fraction

from . import mic, propagation
from .input import BANDS, ZONES, require


def check_occupancy(config, data):
    require(all(data['occupancy'][zone] <= config['capacity'][zone] for zone in ZONES))


def measure(config, occupancy, routes, bands, requested):
    sums, arrivals = propagation.sum_paths(routes, bands, config['W'])
    seats, tails = {}, {}
    failures = []
    A = Fraction(occupancy['area'] + sum(occupancy['counts'].values()), 2)
    T1 = 1 / (1 + A)
    T2 = T1 / (1 + A)
    for zone in ZONES:
        for band in BANDS:
            vector = sums[zone, band]
            energy = propagation.energy(vector)
            limits = config['limits'][zone][band]
            status = ('BELOW_MIN' if energy < Fraction(limits['min']) else
                      'ABOVE_MAX' if energy > Fraction(limits['max']) else 'PASS')
            seats[zone, band] = {'vector': vector, 'E': energy, 'limits': limits, 'status': status}
            if status != 'PASS':
                failures.append(f'{zone}:{band}:{status}')
    for band in BANDS:
        tails[band,] = {'A': A, 'T0': 1, 'T1': T1, 'T2': T2, 'pass': T2 <= Fraction(1, 4)}
        if not tails[band,]['pass']:
            failures.append(f'TAIL:{band}')
    loop, gate = mic.gate(sums, config['k'], requested)
    for band in BANDS:
        loop[band,]['vector'] = sums['M', band]
    failures.extend(f'LOOP:{band}' for band in BANDS if not loop[band,]['stable'])
    return {'arrival': arrivals, 'seat': seats, 'tail': tails,
            'loop': loop, 'gate': {(): gate},
            'release': {(): {'status': 'DEGRADED' if failures else 'READY', 'failures': failures}}}
