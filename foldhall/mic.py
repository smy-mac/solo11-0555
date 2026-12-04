"""Single-loop feedback gate."""
from fractions import Fraction

from .input import BANDS
from .propagation import energy


def gate(sums, gain, requested):
    loop = {}
    for band in BANDS:
        vector = sums['M', band]
        squared = Fraction(gain[band]) ** 2 * energy(vector)
        loop[band,] = {'vector': vector, 'L2': squared, 'stable': squared < 1}
    stable = all(item['stable'] for item in loop.values())
    status = ('ON' if stable else 'BLOCKED') if requested else 'OFF'
    return loop, {'stable': stable, 'status': status, 'requested': requested}
