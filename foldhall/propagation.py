"""Exact path contributions within the current acoustic trial."""
from fractions import Fraction

from .input import BANDS, POINTS

PHASE = ((1, 0), (0, -1), (-1, 0), (0, 1))


def synthetic_routes(paths):
    return {(source, point, kind): {**route, 'origin': paths['origin'],
                                   'multiplier': 1 if kind == 'direct' else '1/2'}
            for source, points in paths['pairs'].items() for point, pair in points.items()
            for kind, route in pair.items()}


def sum_paths(routes, bands, cutoff):
    sums = {(point, band): [Fraction(0), Fraction(0)] for point in POINTS for band in BANDS}
    arrivals = {}
    for (source, point, kind), route in sorted(routes.items()):
        for p, band in enumerate(BANDS, 1):
            emitted = bands[source, band]
            t = emitted['d'] + route['length']
            q = p * t % 4
            status = route['status']
            if status == 'OPEN' and point != 'M' and t >= cutoff:
                status = 'LATE'
            amplitude = emitted['a'] * Fraction(route['multiplier']) if status == 'OPEN' else 0
            vector = [amplitude * component for component in PHASE[q]]
            target = sums[point, band]
            target[0] += vector[0]
            target[1] += vector[1]
            arrivals[source, point, kind, band] = {'t': t, 'q': q, 'a': emitted['a'],
                                                   'status': status, 'vector': vector}
    return sums, arrivals


def energy(vector):
    return sum(part * part for part in vector)
