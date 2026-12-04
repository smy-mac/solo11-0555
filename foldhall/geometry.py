"""Curtain position and geometric route inventory."""
from .input import POINTS, SOURCES


def snapshot(config, data, previous):
    covered = list(range(1, data['f'] + 1))
    panel = {'enabled': data['panel'], 'j': config['j'], 'h': config['h']}
    position = {'covered': covered, 'area': data['f'], 'panel': panel}
    position['before'] = None if previous is None else {
        key: previous[key] for key in ('covered', 'area', 'panel')
    }
    status = 'PANEL_OFF' if not panel['enabled'] else 'OCCLUDED' if panel['j'] in covered else 'OPEN'
    routes = {}
    for source in SOURCES:
        for point in POINTS:
            distance = abs(config['x'][source] - config['x'][point])
            routes[source, point, 'direct'] = {'length': distance, 'status': 'OPEN', 'multiplier': 1}
            routes[source, point, 'reflection'] = {
                'length': distance + 2 * panel['h'], 'status': status, 'multiplier': '1/2'
            }
    return position, routes
