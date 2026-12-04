"""Run the checked-in teaching events through the production event dispatcher."""
from . import store
from .input import Problem, load


class Interrupted(Exception):
    pass


def interrupt():
    raise Interrupted


def demo(db, directory):
    store.initialize(db)
    output = {}
    for name in ('geometry', 'drive', 'field', 'alpha', 'beta', 'gamma'):
        with (directory / f'{name}.json').open(encoding='utf-8') as stream:
            events = load(stream)
        command = events[0]['mode']
        results = []
        for event in events:
            scene, eid = event['scene'], event['event']
            expected = {'invalid': 'INVALID_INPUT', 'stale': 'REVISION_CONFLICT'}.get(eid)
            if name == 'beta' and eid == 't7':
                before = store.report(db, scene)
                try:
                    store.process(db, command, event, before_commit=interrupt)
                except Interrupted:
                    if store.report(db, scene) != before:
                        raise RuntimeError('Rollback changed committed evidence')
            try:
                receipt = store.process(db, command, event)
            except Problem as exc:
                if exc.args[0] != expected:
                    raise
                results.append({'event': eid, 'error': exc.args[0]})
                continue
            if expected:
                raise RuntimeError(f'Fixture unexpectedly accepted {eid}')
            report = store.report(db, scene, receipt['revision'])
            entities = report['entities']
            results.append({'receipt': receipt, **{key: entities[key] for key in (
                'curtain', 'amplifier', 'seat', 'tail', 'loop', 'gate', 'profile', 'release'
            ) if entities[key]},
                'routes': [row for row in entities['route'] if row['source'] == 'A' and row['point'] == 'Z1'],
                'candidates': [{key: row[key] for key in ('candidate_id', 'eligible', 'power', 'failures')}
                               for row in entities['candidate']]})
        audit = store.audit(db, events[0]['scene'])
        if audit['status'] != 'OK':
            return audit
        output[name] = {'results': results, 'audit': audit}
    return {'status': 'OK', 'scenarios': output}
