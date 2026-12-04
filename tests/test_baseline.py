import copy
import json
import io
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stdout
from pathlib import Path

from foldhall import store
from foldhall.__main__ import main
from foldhall.demo import Interrupted, interrupt
from foldhall.input import Problem

ROOT = Path(__file__).resolve().parents[1]


class Benches(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / 'hall.sqlite'
        self.db = self.enterContext(closing(store.connect(self.path)))
        store.initialize(self.db)

    def plan(self, name):
        return json.loads((ROOT / 'fixtures' / f'{name}.json').read_text())

    def apply(self, events):
        for event in events:
            store.process(self.db, events[0]['mode'], event)

    def report(self, scene, revision=None):
        return store.report(self.db, scene, revision)['entities']

    def cli(self, command, *args, code=0):
        output = io.StringIO()
        with redirect_stdout(output):
            result = main([command, '--db', str(self.path), *map(str, args)])
        self.assertEqual(result, code, output.getvalue())
        return json.loads(output.getvalue())

    def event_cli(self, command, event, code=0):
        path = self.path.with_suffix('.json')
        path.write_text(json.dumps(event))
        return self.cli(command, '--input', path, code=code)

    def energy(self, entities):
        return {(r['point'], r['band']): r['E'] for r in entities['seat']}

    def check_energy(self, entities, low, high):
        self.assertEqual(self.energy(entities), {(zone, band): value for zone in ('Z1', 'Z2')
                                                 for band, value in [('low', low), ('high', high)]})

    def test_alpha_curtain_history_and_interruption(self):
        events = self.plan('alpha')
        self.apply(events[:2])
        scene = 'alpha'
        before = self.report(scene)
        self.check_energy(before, '1/4', '9/4')
        self.assertEqual(before['tail'][0]['T2'], 1)
        self.assertEqual(set(before['release'][0]['failures']),
                         {'Z1:low:BELOW_MIN', 'Z2:low:BELOW_MIN', 'TAIL:low', 'TAIL:high'})
        self.assertEqual([(r['point'], r['length']) for r in before['route']
                          if r['source'] == 'A' and r['point'] != 'M'],
                         [('Z1', 2), ('Z1', 4), ('Z2', 4), ('Z2', 6)])
        with self.assertRaises(Interrupted):
            store.process(self.db, 'run', events[2], before_commit=interrupt)
        self.assertEqual(self.report(scene), before)
        self.assertEqual(self.event_cli('run', events[2])['release'], 'READY')
        after = self.report(scene)
        self.check_energy(after, 1, 1)
        self.assertEqual(after['tail'][0]['T2'], '1/4')
        self.assertEqual(after['curtain'][0]['area'], 2)
        self.assertEqual(after['curtain'][0]['before']['covered'], [])
        self.assertTrue(all(r['status'] == 'OCCLUDED' for r in after['route'] if r['kind'] == 'reflection'))
        self.assertEqual(self.report(scene, 1), before)

    def test_beta_thermal_retune_atomic_retry(self):
        events = self.plan('beta')
        self.apply(events[:-1])
        for revision, values in enumerate([(4,4), (0,4), (4,4), (0,0), (0,0), (0,0), (0,0)], 1):
            self.check_energy(self.report('beta', revision), *values)
        heat = [self.report('beta', i)['amplifier'][0] for i in range(1, 8)]
        self.assertEqual([row['Q_after'] for row in heat], [2,2,18,14,10,6,2])
        self.assertEqual((heat[2]['P'], heat[2]['J'], heat[2]['new_lock']), (8,10,True))
        self.assertEqual(heat[3]['reset'], 'TOO_HOT')
        self.assertEqual(self.report('beta', 4)['profile'][0]['status'], 'NO_FEASIBLE_PROFILE')
        self.assertTrue(all(not r['eligible'] for r in self.report('beta', 4)['candidate']))
        before = store.report(self.db, 'beta')
        with self.assertRaises(Interrupted):
            store.process(self.db, 'run', events[-1], before_commit=interrupt)
        with closing(store.connect(self.path)) as reopened:
            self.assertEqual(store.report(reopened, 'beta'), before)
            self.assertEqual(reopened.execute("SELECT count(*) FROM event WHERE scene='beta' AND id='t7'").fetchone(), (0,))
        self.assertTrue(before['entities']['amplifier'][0]['locked_after'])
        receipt = self.event_cli('run', events[-1])
        self.assertEqual(receipt['selected'], 'nominal')
        self.assertEqual(self.event_cli('run', events[-1]), receipt)
        final = self.report('beta')
        self.check_energy(final, 1, 1)
        self.assertEqual([(x['candidate_id'], x['eligible'], x['power']) for x in final['candidate']],
                         [('idle',False,0), ('nominal',True,2), ('strong',True,8)])
        self.assertEqual(final['amplifier'][0]['Q_after'], 2)
        self.assertEqual(final['amplifier'][0]['reset'], 'RESET')
        self.assertTrue(final['amplifier'][1]['fault'])
        for row in [*heat, *final['amplifier']]:
            self.assertEqual(row['Q_after'] + row['C'], row['Q'] + row['P'] + row['J'])
        self.assertEqual(self.cli('audit', '--scene', 'beta')['events'], 9)

    def test_gamma_feedback_and_two_writers(self):
        events = self.plan('gamma')
        self.apply(events[:2])
        first = self.report('gamma')
        self.check_energy(first, '1/4', '9/4')
        self.assertEqual({r['band']: r['L2'] for r in first['loop']}, {'low': '1/9', 'high': 1})
        self.assertEqual(first['gate'][0]['status'], 'BLOCKED')
        self.assertEqual(first['release'][0]['failures'], ['LOOP:high'])
        barrier = threading.Barrier(2)

        def writer(event):
            with closing(store.connect(self.path)) as db:
                barrier.wait(timeout=5)
                try:
                    return store.process(db, 'run', event)['revision']
                except Problem as exc:
                    return exc.args[0]

        other = copy.deepcopy(events[2])
        other['event'] = 'concurrent'
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(writer, (events[2], other)))
        self.assertCountEqual(results, [2, 'REVISION_CONFLICT'])
        self.assertEqual(self.event_cli('run', events[3], code=2)['error'], 'REVISION_CONFLICT')
        final = self.report('gamma')
        self.check_energy(final, 1, 1)
        self.assertEqual({r['L2'] for r in final['loop']}, {'4/9'})
        self.assertEqual(final['gate'][0]['status'], 'ON')
        self.assertEqual(final['occupancy'][0]['counts'], {'Z1': 0, 'Z2': 0})
        self.assertEqual(self.cli('audit', '--scene', 'gamma')['events'], 3)

    def test_geometry_panel_precedence_and_invalid_event(self):
        events = self.plan('geometry')
        self.event_cli('geometry', events[0])
        self.event_cli('geometry', events[1])
        closed = events[2]
        closed['input']['panel'] = False
        self.event_cli('geometry', closed)
        entities = self.report('geometry-example')
        self.assertEqual(len(entities['route']), 12)
        self.assertEqual({row['status'] for row in entities['route'] if row['kind'] == 'reflection'}, {'PANEL_OFF'})
        self.assertEqual(self.event_cli('geometry', events[3], 2)['error'], 'INVALID_INPUT')
        self.assertEqual(self.report('geometry-example'), entities)
        self.assertEqual(self.cli('report', '--scene', 'geometry-example', '--revision', 0)['entities']['route'], [])

    def test_drive_equal_lock_threshold_and_reset_order(self):
        events = self.plan('drive')
        both = events[0]['input']['profile']['A']
        for band in both.values():
            band['r'] = 2
        self.event_cli('drive', events[0])
        self.event_cli('drive', events[1])
        row = self.report('drive-example')['amplifier'][0]
        self.assertEqual((row['Q_after'], row['locked_after']), (8, False))
        self.event_cli('drive', events[2])
        events[3]['input']['health']['A'] = 'FAIL'
        events[3]['input']['reset']['B'] = True
        self.event_cli('drive', events[3])
        rows = self.report('drive-example')['amplifier']
        self.assertEqual((rows[0]['reset'], rows[1]['reset']), ('FAULT_PRESENT', 'NOT_LOCKED'))
        self.assertEqual(rows[0]['Q_after'], 18)
        self.assertTrue(rows[0]['locked_after'])

    def test_field_cutoff_equal_bounds_zero_and_mic_off(self):
        events = self.plan('field')
        config = events[0]['input']
        config['W'] = 4
        config['limits'] = {z: {b: {'min': e, 'max': e} for b in ('high', 'low')}
                            for z, e in [('Z1', 1), ('Z2', 0)]}
        self.event_cli('field', events[0])
        events[1]['input']['mic'] = False
        self.event_cli('field', events[1])
        rows = self.report('field-example')
        self.assertEqual(self.energy(rows), {('Z1','low'):1, ('Z1','high'):1, ('Z2','low'):0, ('Z2','high'):0})
        self.assertTrue(all(x['status'] == 'PASS' for x in rows['seat']))
        self.assertEqual(rows['gate'][0]['status'], 'OFF')
        late = [r for r in rows['arrival'] if r['point'] == 'Z2' and r['kind'] == 'direct']
        self.assertTrue(all(r['t'] == 4 and r['status'] == 'LATE' for r in late))
        zero = [r for r in rows['arrival'] if r['point'] == 'Z1' and r['kind'] == 'direct' and r['source'] == 'B']
        self.assertTrue(all(r['status'] == 'OPEN' and r['vector'] == [0,0] for r in zero))
        self.assertEqual(self.event_cli('field', events[2])['gate'], 'BLOCKED')
        self.assertTrue(any(r['point'] == 'M' and r['kind'] == 'reflection' and r['status'] == 'OPEN'
                            for r in self.report('field-example')['arrival']))

    def test_retune_tie_no_trial_pollution(self):
        events = self.plan('beta')
        self.apply(events[:-1])
        candidates = events[-1]['input']['profile_action']['candidates']
        candidates['AAA'] = copy.deepcopy(candidates['nominal'])
        candidates['clipping'] = copy.deepcopy(candidates['strong'])
        candidates['clipping']['A']['low']['r'] = 3
        receipt = store.process(self.db, 'run', events[-1])
        self.assertEqual(receipt['selected'], 'AAA')
        report = self.report('beta')
        self.assertEqual(len(report['emission']), 4)
        self.assertEqual(report['amplifier'][0]['Q_after'], 2)
        clipped = next(r for r in report['candidate'] if r['candidate_id'] == 'clipping')
        self.assertIn('CLIPPED:A:low', clipped['failures'])
        self.assertIn('NEW_THERMAL_LOCK:A', clipped['failures'])

    def test_repair_keeps_lock_and_zero_drive_preserves_diagnostics(self):
        events = self.plan('drive')
        events[0]['N'] = 5
        self.apply(events[:3])
        third = events[3]
        third['input']['health']['A'] = 'FAIL'
        self.event_cli('drive', third)
        fourth = copy.deepcopy(third)
        fourth.update(event='t3', tick=3, expected_revision=3)
        fourth['input']['health']['A'] = 'REPAIR'
        self.event_cli('drive', fourth)
        state = self.report('drive-example')
        self.assertEqual((state['amplifier'][0]['fault'], state['amplifier'][0]['locked_after'],
                          state['amplifier'][0]['Q_after'], state['amplifier'][0]['reset']),
                         (False, True, 10, 'TOO_HOT'))
        self.assertEqual({(r['r'], r['a'], tuple(r['status'])) for r in state['emission'] if r['source'] == 'A'},
                         {(3, 0, ('THERMAL_LOCK',))})
        scene = self.plan('field')
        scene[0]['input']['limits']['Z1']['low'] = {'min': 0, 'max': 0}
        for source in scene[1]['input']['emitted'].values():
            for band in source.values():
                band['a'] = 0
        self.apply(scene[:2])
        self.check_energy(self.report('field-example'), 0, 0)
        self.assertTrue(all(r['vector'] == [0, 0] for r in self.report('field-example')['arrival']))

    def test_canonical_events_sequence_and_mode(self):
        events = self.plan('gamma')
        original = self.event_cli('run', events[0])
        again = copy.deepcopy(events[0])
        again['input']['k']['low'] = '4/6'
        self.assertEqual(self.event_cli('run', again), original)
        again['input']['k']['low'] = '1/2'
        self.assertEqual(self.event_cli('run', again, 2)['error'], 'EVENT_CONFLICT')
        wrong = copy.deepcopy(events[1])
        wrong['tick'] = 1
        self.assertEqual(self.event_cli('run', wrong, 2)['error'], 'TICK_ORDER')
        geometry = self.plan('geometry')[1]
        geometry['scene'], geometry['event'] = 'gamma', 'foreign'
        self.assertEqual(self.event_cli('geometry', geometry, 2)['error'], 'MODE_CONFLICT')
        self.apply(events[:3])
        end = {**events[2], 'event': 'end', 'tick': 2, 'expected_revision': 2}
        self.assertEqual(self.event_cli('run', end, 2)['error'], 'SCENE_COMPLETE')
        self.assertEqual(self.event_cli('run', events[2])['revision'], 2)

    def test_input_rejection_and_busy_retry(self):
        event = self.plan('geometry')[0]
        path = self.path.with_suffix('.json')
        for text in ('{"N":1,"N":2}', '{"N":1.0}', '{"N":NaN}', '{'):
            path.write_text(text)
            self.assertEqual(self.cli('geometry', '--input', path, code=2)['error'], 'INVALID_INPUT')
        for field, value in [('h', True), ('j', 3), ('unknown', 1)]:
            changed = copy.deepcopy(event)
            changed['input'][field] = value
            self.assertEqual(self.event_cli('geometry', changed, 2)['error'], 'INVALID_INPUT')
        self.db.execute('BEGIN IMMEDIATE')
        self.assertEqual(self.event_cli('geometry', event, 3)['error'], 'DB_BUSY')
        self.db.rollback()
        self.assertEqual(self.event_cli('geometry', event)['revision'], 0)

    def test_demo_repeat_and_audit_difference(self):
        first = self.cli('demo')
        second = self.cli('demo')
        self.assertEqual(first, second)
        cases = first['scenarios']
        self.assertEqual(cases['geometry']['results'][-1]['error'], 'INVALID_INPUT')
        self.assertEqual([(r['length'], r['status']) for r in cases['geometry']['results'][1]['routes']],
                         [(2, 'OPEN'), (4, 'OPEN')])
        for result, expected in zip(cases['drive']['results'][1:], [(2,0,2), (8,10,18), (0,0,14)]):
            amp = result['amplifier'][0]
            self.assertEqual((amp['P'], amp['J'], amp['Q_after']), expected)
        normal, blocked = cases['field']['results'][1:]
        self.check_energy(normal, 1, 1)
        self.check_energy(blocked, '1/4', '9/4')
        self.assertEqual((normal['gate'][0]['status'], blocked['gate'][0]['status']), ('ON', 'BLOCKED'))
        self.assertEqual(self.db.execute('SELECT count(*) FROM event').fetchone(), (25,))
        self.db.execute("UPDATE seat SET data='{}' WHERE scene='alpha' AND revision=1 AND point='Z1' AND band='low'")
        result = self.cli('audit', '--scene', 'alpha', code=3)
        self.assertEqual((result['status'], result['table']), ('AUDIT_DIFFERENCE', 'seat'))
        self.assertEqual(self.db.execute("SELECT data FROM seat WHERE scene='alpha' AND revision=1 AND point='Z1' AND band='low'").fetchone(), ('{}',))
        self.assertEqual(self.db.execute('PRAGMA foreign_key_check').fetchall(), [])
