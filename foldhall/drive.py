"""Amplifier health, reset, clipping and per-source thermal ledger."""
from .input import BANDS, SOURCES


def initial():
    return {source: {'Q_after': 0, 'fault': False, 'locked_after': False} for source in SOURCES}


def prepare(previous, data):
    result = {}
    for source in SOURCES:
        old = previous[source]
        health = data['health'][source]
        fault = old['fault'] if health == 'KEEP' else health == 'FAIL'
        Q, locked = old['Q_after'], old['locked_after']
        reset = 'NOT_REQUESTED'
        if data['reset'][source]:
            if not locked:
                reset = 'NOT_LOCKED'
            elif fault:
                reset = 'FAULT_PRESENT'
            elif Q > 2:
                reset = 'TOO_HOT'
            else:
                reset, locked = 'RESET', False
        result[source] = {'Q': Q, 'fault': fault, 'locked': locked, 'reset': reset, 'health': health}
    return result


def account(profile, prepared):
    sources, bands = {}, {}
    for source, state in prepared.items():
        reasons = [reason for reason, active in (
            ('FAULT_PRESENT', state['fault']), ('THERMAL_LOCK', state['locked'])
        ) if active]
        P = J = 0
        for band in BANDS:
            request = profile[source][band]
            r = request['r']
            a = 0 if reasons else min(r, 2)
            clipping = not reasons and r > 2
            P += a * a
            J += r * r - a * a if not reasons else 0
            bands[source, band] = {**request, 'a': a, 'status': reasons or (['CLIPPED'] if clipping else ['ACTIVE'])}
        Q = state['Q']
        C = min(Q, 4)
        after = Q - C + P + J
        new_lock = not state['locked'] and after > 8
        sources[source] = {**state, 'P': P, 'J': J, 'C': C, 'Q_after': after,
                           'locked_after': state['locked'] or new_lock, 'new_lock': new_lock}
    return sources, bands
