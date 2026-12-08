"""Regression coverage for optional personal-exposure seating on ``run``.

The two listeners 甲/乙 (ASCII ids ``jia``/``yi`` with display names) use the
exact teaching hall from the task brief:

* coordinates A,B,Z1,Z2,M = 0,2,1,0,0; h=j=1; empty curtain, panel off;
* early-arrival window W=5 ms; one seat per zone; both bands' zone energy
  range 0..16; mic off with gain k=0;
* both amplifiers healthy, no reset; low band emits 1 per source, high band
  silent; all initial delays zero -> Z1 low energy 4, Z2 low energy 0;
* each person's three-beat low-band cap is 8 (equality is allowed).

The tests drive the public entry points only: ``store.process`` (report
beat / correct-and-resend with the same event id), ``store.report`` (the
instructor's ledger view), ``store.audit`` (replay recomputation) and the
CLI ``run``/``report``/``audit`` wrappers.  They also exercise the read-only
segment search directly to prove trials never book a dose.
"""
import copy
import io
import json
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from fractions import Fraction
from pathlib import Path

from foldhall import input as fold_input
from foldhall import seating, store
from foldhall.__main__ import main
from foldhall.input import Problem

JIA, YI = 'jia', 'yi'
BOTH = {JIA: ['Z1', 'Z2'], YI: ['Z1', 'Z2']}
JIA_Z1 = {JIA: ['Z1'], YI: ['Z1', 'Z2']}


def base_profile(bd=0, br=1):
    """Low band: A r=1 d=0, B r=1 d=bd; high band silent."""
    return {
        'A': {'low': {'r': 1, 'd': 0}, 'high': {'r': 0, 'd': 0}},
        'B': {'low': {'r': br, 'd': bd}, 'high': {'r': 0, 'd': 0}},
    }


def make_create(scene='seat', n_beats=6, people=None, seating_block=None,
                profile=None, capacity=None):
    people = people or [{'id': JIA, 'limit': 8, 'name': '甲'},
                        {'id': YI, 'limit': 8, 'name': '乙'}]
    data = {
        'x': {'A': 0, 'B': 2, 'Z1': 1, 'Z2': 0, 'M': 0},
        'h': 1, 'j': 1,
        'capacity': capacity or {'Z1': 1, 'Z2': 1},
        'limits': {zone: {band: {'min': 0, 'max': 16} for band in ('low', 'high')}
                   for zone in ('Z1', 'Z2')},
        'W': 5,
        'k': {'low': 0, 'high': 0},
        'profile': profile or base_profile(),
        'seating': seating_block or {'people': people},
    }
    return {'action': 'create', 'scene': scene, 'event': 'create',
            'expected_revision': 0, 'mode': 'run', 'version': 1, 'N': n_beats,
            'input': data}


def make_cond(f=0, panel=False, mic=False, action=None, health=None, reset=None):
    return {
        'f': f, 'panel': panel, 'mic': mic,
        'health': health or {'A': 'KEEP', 'B': 'KEEP'},
        'reset': reset or {'A': False, 'B': False},
        'profile_action': action or {'kind': 'KEEP'},
    }


def make_future(present, allowed, **cond_kw):
    return {'present': present, 'allowed': allowed, 'conditions': make_cond(**cond_kw)}


def make_tick(scene, event_id, tick, expected_revision, present, allowed,
              future=None, **cond_kw):
    data = make_cond(**cond_kw)
    data['seating'] = {'present': list(present), 'allowed': dict(allowed)}
    if future is not None:
        data['seating']['future'] = future
    return {'action': 'tick', 'scene': scene, 'event': event_id,
            'expected_revision': expected_revision, 'tick': tick, 'input': data}


def seating_rows(report):
    return {row['person']: row for row in report['entities']['seating']}


def low_energies(report):
    return {(row['point'], row['band']): row['E']
            for row in report['entities']['seat'] if row['band'] == 'low'}


class SeatingHarness(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / 'hall.sqlite'
        self.db = self.enterContext(closing(store.connect(self.path)))
        store.initialize(self.db)

    def cli(self, command, *args, code=0):
        output = io.StringIO()
        with redirect_stdout(output):
            result = main([command, '--db', str(self.path), *map(str, args)])
        self.assertEqual(result, code, output.getvalue())
        return json.loads(output.getvalue())

    def event_cli(self, event, code=0):
        path = self.path.with_suffix('.json')
        path.write_text(json.dumps(event))
        return self.cli('run', '--input', path, code=code)

    def process(self, event):
        return store.process(self.db, 'run', event)

    def report(self, scene, revision=None):
        return store.report(self.db, scene, revision)

    def counts(self, scene):
        return (self.db.execute('SELECT count(*) FROM seating WHERE scene=?', (scene,)).fetchone()[0],
                self.db.execute('SELECT count(*) FROM rehearsal WHERE scene=?', (scene,)).fetchone()[0],
                self.db.execute('SELECT count(*) FROM event WHERE scene=?', (scene,)).fetchone()[0])

    def planner_context(self, scene, tick_event, beat, revision_state):
        """Validate a tick and build the read-only search context at a revision."""
        validated = fold_input.validate(copy.deepcopy(tick_event), 'run')
        config = json.loads(self.db.execute(
            'SELECT initial FROM scene WHERE id=?', (scene,)).fetchone()[0])
        amp_rows = store.rows_at(self.db, scene, revision_state, 'amplifier')
        prev_amps = {source: amp_rows[(source,)] for source in ('A', 'B')}
        current_profile = store.rows_at(self.db, scene, revision_state, 'profile')[()]['profile']
        ledger = seating.load_ledger(self.db, scene)
        report = validated['input']['seating']
        conditions = {key: validated['input'][key] for key in seating.CONDITION_KEYS}
        context = seating.search_segments(
            config, beat, conditions, report, ledger, prev_amps, current_profile)
        plan = seating.plan_segment(
            config, beat, conditions, report, ledger, prev_amps, current_profile)
        return context, plan


class BeatZeroAndRecommendationTests(SeatingHarness):
    def test_beat0_canonical_chart_doses_ready_and_audit(self):
        scene = 'jia-yi'
        self.process(make_create(scene))
        receipt = self.process(make_tick(scene, 't0', 0, 0, [JIA, YI], BOTH))
        self.assertEqual(receipt['revision'], 1)
        self.assertEqual(receipt['release'], 'READY')
        self.assertEqual(receipt['seating']['assignment'], {JIA: 'Z1', YI: 'Z2'})
        self.assertEqual(receipt['seating']['doses'], {JIA: 4, YI: 0})
        self.assertEqual(receipt['seating']['windows'], {JIA: 4, YI: 0})
        self.assertEqual(receipt['seating']['margins'], {JIA: 4, YI: 8})
        self.assertEqual(receipt['seating']['reserved_for'], [YI])

        report = self.report(scene, 1)
        self.assertEqual(low_energies(report), {('Z1', 'low'): 4, ('Z2', 'low'): 0})
        people = seating_rows(report)
        self.assertEqual(set(people), {JIA, YI})
        self.assertEqual((people[JIA]['zone'], people[JIA]['dose'],
                          people[JIA]['window'], people[JIA]['margin']),
                         ('Z1', 4, 4, 4))
        self.assertEqual((people[YI]['zone'], people[YI]['dose'],
                          people[YI]['window'], people[YI]['margin']),
                         ('Z2', 0, 0, 8))
        # The report's top-level view carries the official chart and plan.
        self.assertEqual(report['seating']['assignment'], {JIA: 'Z1', YI: 'Z2'})
        self.assertEqual(report['seating']['plan']['basis'], seating.BASIS)
        self.assertEqual(report['seating']['plan']['summary']['segment_beats'], [0])
        self.assertEqual(store.audit(self.db, scene)['status'], 'OK')

    def test_free_future_late_move_recommendation_names_reserved_person(self):
        scene = 'free-future'
        self.process(make_create(scene))
        self.process(make_tick(scene, 't0', 0, 0, [JIA, YI], BOTH))

        t1 = make_tick(scene, 't1', 1, 1, [JIA, YI], BOTH,
                       future=[make_future([JIA, YI], BOTH)])
        # The read-only trial sees both philosophies with the brief's numbers.
        context, plan = self.planner_context(scene, t1, 1, 1)
        self.assertEqual((context['checked'], len(context['feasible'])), (4, 3))

        late = early = None
        for sequence, windows in context['feasible']:
            first, second = sequence[0], sequence[1]
            if first == {JIA: 'Z1', YI: 'Z2'} and second == {JIA: 'Z2', YI: 'Z1'}:
                late = windows
            if first == {JIA: 'Z2', YI: 'Z1'} and second == {JIA: 'Z2', YI: 'Z1'}:
                early = windows
        self.assertIsNotNone(late)
        self.assertIsNotNone(early)
        # Late swap at beat 2: 甲 ends at the cap (8), 乙 keeps 4.
        self.assertEqual(late[JIA][1], Fraction(8))
        self.assertEqual(late[YI][1], Fraction(4))
        # Early swap maintained: 甲 keeps 4, 乙 reaches the cap (8).
        self.assertEqual(early[JIA][1], Fraction(4))
        self.assertEqual(early[YI][1], Fraction(8))

        # The deterministic basis defers the move for the confirmed beat.
        self.assertEqual(plan['adopted']['assignment'], {JIA: 'Z1', YI: 'Z2'})
        self.assertEqual(plan['reserved_for'], [YI])
        future_view = plan['segment'][1]
        self.assertEqual(future_view['beat'], 2)
        self.assertEqual(future_view['assignment'], {JIA: 'Z2', YI: 'Z1'})
        self.assertEqual(future_view['windows'], {JIA: 8, YI: 4})
        self.assertEqual(future_view['margins'], {JIA: 0, YI: 4})

        # A direct trial writes nothing: no rows, no events, no dose ledger.
        before = self.counts(scene)
        seating.load_ledger(self.db, scene)
        seating.search_segments(
            json.loads(self.db.execute('SELECT initial FROM scene WHERE id=?', (scene,)).fetchone()[0]),
            1, {k: t1['input'][k] for k in seating.CONDITION_KEYS},
            fold_input.validate(copy.deepcopy(t1), 'run')['input']['seating'],
            seating.load_ledger(self.db, scene),
            {s: store.rows_at(self.db, scene, 1, 'amplifier')[(s,)] for s in ('A', 'B')},
            store.rows_at(self.db, scene, 1, 'profile')[()]['profile'])
        self.assertEqual(self.counts(scene), before)
        self.assertEqual(before, (2, 1, 2))

        receipt = self.process(t1)
        self.assertEqual(receipt['revision'], 2)
        self.assertEqual(receipt['seating']['assignment'], {JIA: 'Z1', YI: 'Z2'})
        self.assertEqual(receipt['seating']['windows'], {JIA: 8, YI: 0})
        self.assertEqual(receipt['seating']['reserved_for'], [YI])
        # Resending the successful report returns the original receipt and
        # books no additional dose or plan row.
        again = self.process(copy.deepcopy(t1))
        self.assertEqual(again, receipt)
        self.assertEqual(self.counts(scene), (4, 2, 3))
        total_dose = sum(json.loads(row[0])['dose'] for row in self.db.execute(
            'SELECT data FROM seating WHERE scene=?', (scene,)))
        self.assertEqual(total_dose, 8)  # beat0 4+0 and beat1 4+0

        report = self.report(scene, 2)
        self.assertEqual(report['seating']['plan']['summary']['segment_beats'], [1, 2])
        self.assertEqual(store.audit(self.db, scene)['status'], 'OK')


class WholeSegmentForesightTests(SeatingHarness):
    def test_free_late_path_books_adopted_swap_and_matches_forecast(self):
        scene = 'late-path'
        self.process(make_create(scene))
        self.process(make_tick(scene, 't0', 0, 0, [JIA, YI], BOTH))
        r1 = self.process(make_tick(
            scene, 't1', 1, 1, [JIA, YI], BOTH,
            future=[make_future([JIA, YI], BOTH)]))
        self.assertEqual(r1['seating']['assignment'], {JIA: 'Z1', YI: 'Z2'})

        # Beat 2 is reported with the same free constraints and follows the
        # adopted late sheet: keeping 甲 in Z1 would sum to 12, so the real
        # beat-2 chart is the swap forecast at beat 1.
        r2 = self.process(make_tick(scene, 't2', 2, 2, [JIA, YI], BOTH))
        self.assertEqual(r2['revision'], 3)
        self.assertEqual(r2['release'], 'READY')
        self.assertEqual(r2['seating']['assignment'], {JIA: 'Z2', YI: 'Z1'})
        self.assertEqual(r2['seating']['doses'], {JIA: 0, YI: 4})
        self.assertEqual(r2['seating']['windows'], {JIA: 8, YI: 4})
        forecast_t2 = self.report(scene, 2)['seating']['plan']['segment'][1]
        self.assertEqual(forecast_t2['assignment'], r2['seating']['assignment'])
        self.assertEqual(forecast_t2['windows'], {JIA: 8, YI: 4})
        self.assertEqual(store.audit(self.db, scene)['status'], 'OK')

    def test_foreknown_beat2_constraint_forces_early_swap_path_b(self):
        scene = 'path-b'
        self.process(make_create(scene))
        self.process(make_tick(scene, 't0', 0, 0, [JIA, YI], BOTH))
        # From beat 1 the sheet knows beat 2 forces 甲 into Z1; keeping the
        # original seat at beat 1 would make 甲's beat-2 window 12.
        t1 = make_tick(scene, 't1', 1, 1, [JIA, YI], BOTH,
                       future=[make_future([JIA, YI], JIA_Z1)])
        r1 = self.process(t1)
        self.assertEqual(r1['seating']['assignment'], {JIA: 'Z2', YI: 'Z1'})
        self.assertEqual(r1['seating']['windows'], {JIA: 4, YI: 4})

        # Beat 2 is reported for real with the original field and 甲 forced
        # back to Z1: the early swap made the whole segment feasible.
        r2 = self.process(make_tick(scene, 't2', 2, 2, [JIA, YI], JIA_Z1))
        self.assertEqual(r2['revision'], 3)
        self.assertEqual(r2['release'], 'READY')
        self.assertEqual(r2['seating']['assignment'], {JIA: 'Z1', YI: 'Z2'})
        self.assertEqual(r2['seating']['doses'], {JIA: 4, YI: 0})
        self.assertEqual(r2['seating']['windows'], {JIA: 8, YI: 4})

        # Beat 3 restores the original field (nothing was retuned on this
        # path) and 甲 keeps Z1; beat 0 has left the three-beat window.
        r3 = self.process(make_tick(scene, 't3', 3, 3, [JIA, YI], JIA_Z1))
        self.assertEqual(r3['revision'], 4)
        self.assertEqual(r3['release'], 'READY')
        self.assertEqual(r3['seating']['windows'], {JIA: 8, YI: 4})
        self.assertEqual(store.audit(self.db, scene),
                         {'status': 'OK', 'scene': scene, 'events': 5})
        self.assertEqual(self.cli('audit', '--scene', scene)['events'], 5)

    def test_rejected_forced_move_preserves_state_and_same_event_correction_path_a(self):
        scene = 'path-a-cli'
        self.event_cli(make_create(scene))
        self.event_cli(make_tick(scene, 't0', 0, 0, [JIA, YI], BOTH))
        # Beat 1 carries the free beat-2 sheet; the defer basis really keeps
        # the original seats at beat 1 (late-move path).
        r1 = self.event_cli(make_tick(
            scene, 't1', 1, 1, [JIA, YI], BOTH,
            future=[make_future([JIA, YI], BOTH)]))
        self.assertEqual(r1['seating']['assignment'], {JIA: 'Z1', YI: 'Z2'})

        # Beat 2 changes the plan: 甲 must sit Z1 under the original acoustic
        # field.  Window would be 4 (t0) + 4 (t1) + 4 (t2) = 12 -> reject.
        bad = make_tick(scene, 't2', 2, 2, [JIA, YI], JIA_Z1)
        err = self.event_cli(bad, code=2)
        self.assertEqual(err['error'], 'SEATING_INFEASIBLE')
        violation = err['detail']['violations'][0]
        self.assertEqual((violation['person'], violation['window'],
                          violation['limit'], violation['excess']),
                         (JIA, 12, 8, 4))
        # The rejection wrote nothing: revision/pending tick stay at 2, the
        # event id is free for correction and the booked chart is untouched.
        mode, revision, next_tick, _n, _initial = store.front(self.db, scene)
        self.assertEqual((mode, revision, next_tick), ('run', 2, 2))
        self.assertIsNone(self.db.execute(
            'SELECT 1 FROM event WHERE scene=? AND id=?', (scene, 't2')).fetchone())
        latest = self.report(scene)
        self.assertEqual(latest['revision'], 2)
        self.assertEqual(latest['seating']['assignment'], {JIA: 'Z1', YI: 'Z2'})
        self.assertEqual({p: row['window'] for p, row in seating_rows(latest).items()},
                         {JIA: 8, YI: 0})

        # Correct with the SAME event id: SET B low delay to 2 ms, which
        # cancels the two low contributions at Z1 (zone energies 0 and 4).
        good = make_tick(scene, 't2', 2, 2, [JIA, YI], JIA_Z1,
                         action={'kind': 'SET', 'profile': base_profile(bd=2)})
        r2 = self.event_cli(good)
        self.assertEqual(r2['revision'], 3)
        self.assertEqual(r2['release'], 'READY')
        self.assertEqual(low_energies(self.report(scene, 3)),
                         {('Z1', 'low'): 0, ('Z2', 'low'): 4})
        self.assertEqual(r2['seating']['assignment'], {JIA: 'Z1', YI: 'Z2'})
        self.assertEqual(r2['seating']['doses'], {JIA: 0, YI: 4})
        self.assertEqual(r2['seating']['windows'], {JIA: 8, YI: 4})

        # A successful resend with the identical request only returns the
        # original receipt and must not add another dose.
        r2_again = self.event_cli(copy.deepcopy(good))
        self.assertEqual(r2_again, r2)
        self.assertEqual(self.counts(scene), (6, 3, 4))

        # Beat 3 restores the original field with a SET back to d=0; beat 0
        # has exited the window, so 甲's window is 4 (t1) + 0 (t2) + 4 (t3).
        t3 = make_tick(scene, 't3', 3, 3, [JIA, YI], JIA_Z1,
                      action={'kind': 'SET', 'profile': base_profile(bd=0)})
        r3 = self.event_cli(t3)
        self.assertEqual(r3['revision'], 4)
        self.assertEqual(r3['seating']['doses'], {JIA: 4, YI: 0})
        self.assertEqual(r3['seating']['windows'], {JIA: 8, YI: 4})

        shown = self.cli('report', '--scene', scene, '--revision', 4)
        self.assertEqual(shown['seating']['assignment'], {JIA: 'Z1', YI: 'Z2'})
        self.assertEqual({row['person']: (row['zone'], row['dose'], row['window'])
                          for row in shown['seating']['people']},
                         {JIA: ('Z1', 4, 8), YI: ('Z2', 0, 4)})
        audit = self.cli('audit', '--scene', scene)
        self.assertEqual(audit, {'status': 'OK', 'scene': scene, 'events': 5})

    def test_absence_counts_zero_and_old_dose_survives(self):
        scene = 'absent'
        self.process(make_create(scene))
        self.process(make_tick(scene, 't0', 0, 0, [JIA, YI], BOTH))
        # Beat 1 only 甲 arrives; f=1 keeps the absorption tail at T2=1/4
        # with a single seated listener.  The safe basis seats 甲 in Z2.
        r1 = self.process(make_tick(scene, 't1', 1, 1, [JIA], {JIA: ['Z1', 'Z2']}, f=1))
        self.assertEqual(r1['release'], 'READY')
        self.assertEqual(r1['seating']['assignment'], {JIA: 'Z2'})
        # The summary covers the whole roster; the absent 乙 books zero.
        self.assertEqual(r1['seating']['windows'], {JIA: 4, YI: 0})
        rev1 = self.report(scene, 2)
        self.assertEqual([row['person'] for row in rev1['entities']['seating']], [JIA])

        # Beat 2 both return and 甲 is forced to Z1.  乙's missing beat 1 is
        # zero; 甲 still carries the beat-0 dose inside the window.
        r2 = self.process(make_tick(scene, 't2', 2, 2, [JIA, YI], JIA_Z1))
        self.assertEqual(r2['seating']['assignment'], {JIA: 'Z1', YI: 'Z2'})
        self.assertEqual(r2['seating']['windows'], {JIA: 8, YI: 0})
        self.assertEqual(store.audit(self.db, scene)['status'], 'OK')

    def test_future_trial_follows_fault_state_and_synthesized_cancellation(self):
        scene = 'fault-trial'
        self.process(make_create(scene))
        self.process(make_tick(scene, 't0', 0, 0, [JIA, YI], BOTH))
        # The attached beat-2 sheet marks source B FAILED while keeping the
        # same profile; the trial chain must carry that amplifier end state.
        future_fault = make_future(
            [JIA, YI], BOTH, health={'A': 'KEEP', 'B': 'FAIL'})
        r1 = self.process(make_tick(scene, 't1', 1, 1, [JIA, YI], BOTH,
                                    future=[future_fault]))
        # With B silent at beat 2 each zone's low energy drops to 1; keeping
        # 甲 in Z1 at beat 1 would add 4+4+>=1 > 8 over the segment, so the
        # whole-segment planner moves 甲 early.
        self.assertEqual(r1['seating']['assignment'], {JIA: 'Z2', YI: 'Z1'})
        plan = self.report(scene, 2)['seating']['plan']
        future_view = plan['segment'][1]
        self.assertEqual(future_view['beat'], 2)
        self.assertEqual(future_view['zone_low'], {'Z1': 1, 'Z2': 1})
        self.assertTrue(future_view['amplifier']['B']['fault'])
        self.assertFalse(future_view['amplifier']['A']['fault'])
        # The confirmed beat 1 used the healthy current state, not the
        # forecast fault, and only its own two seating rows were booked.
        amps = {row['source']: row for row in self.report(scene, 2)['entities']['amplifier']}
        self.assertFalse(amps['B']['fault'])
        self.assertEqual(self.counts(scene)[0], 4)
        self.assertEqual(store.audit(self.db, scene)['status'], 'OK')


class RosterAndValidationTests(SeatingHarness):
    def test_four_people_two_seats_per_zone_canonical_split(self):
        people = [{'id': f'p{i}', 'limit': 100} for i in range(1, 5)]
        scene = 'four'
        self.process(make_create(scene, people=people,
                                 capacity={'Z1': 2, 'Z2': 2}))
        receipt = self.process(make_tick(
            scene, 't0', 0, 0, ['p1', 'p2', 'p3', 'p4'],
            {p: ['Z1', 'Z2'] for p in ['p1', 'p2', 'p3', 'p4']}))
        self.assertEqual(receipt['release'], 'READY')
        self.assertEqual(receipt['seating']['assignment'],
                         {'p1': 'Z1', 'p2': 'Z1', 'p3': 'Z2', 'p4': 'Z2'})
        occupancy = self.report(scene, 1)['entities']['occupancy'][0]
        self.assertEqual(occupancy['counts'], {'Z1': 2, 'Z2': 2})
        self.assertEqual(len(self.report(scene, 1)['entities']['seating']), 4)

    def test_create_schema_rejects_bad_rosters(self):
        with self.assertRaises(Problem) as caught:
            self.process(make_create('five', people=[
                {'id': f'p{i}', 'limit': 8} for i in range(5)]))
        self.assertEqual(caught.exception.args[0], 'INVALID_INPUT')
        self.assertIsNone(self.db.execute("SELECT 1 FROM scene WHERE id='five'").fetchone())

        with self.assertRaises(Problem) as caught:
            self.process(make_create('float-cap', people=[{'id': JIA, 'limit': 1.5}]))
        self.assertEqual(caught.exception.args[0], 'INVALID_INPUT')

        with self.assertRaises(Problem) as caught:
            self.process(make_create('dup-id', people=[
                {'id': JIA, 'limit': 8}, {'id': JIA, 'limit': 4}]))
        self.assertEqual(caught.exception.args[0], 'INVALID_INPUT')

        # The obvious ``seats`` alias is accepted and canonicalized.
        alias_event = make_create('alias-ok')
        alias_event['input']['seats'] = alias_event['input'].pop('seating')
        self.assertEqual(self.process(alias_event)['revision'], 0)
        stored = json.loads(self.db.execute(
            "SELECT initial FROM scene WHERE id='alias-ok'").fetchone()[0])
        self.assertIn('seating', stored)
        self.assertNotIn('seats', stored)

    def test_alternate_schema_shapes_are_canonicalized(self):
        # Id-keyed roster mapping, including the bare-limit shorthand.
        event = make_create('alt-map',
                            seating_block={'people': {'jia': 8, 'yi': {'limit': 8}}})
        self.assertEqual(self.process(event)['revision'], 0)
        stored = json.loads(self.db.execute(
            "SELECT initial FROM scene WHERE id='alt-map'").fetchone()[0])
        self.assertEqual([person['id'] for person in stored['seating']['people']],
                         [JIA, YI])
        # Inline record-list attendance (id + zones per record) is accepted
        # and yields the same canonical beat-0 chart.
        tick_event = {
            'action': 'tick', 'scene': 'alt-map', 'event': 't0',
            'expected_revision': 0, 'tick': 0,
            'input': {**make_cond(), 'seating': {'present': [
                {'id': JIA, 'zones': ['Z1', 'Z2']},
                {'id': YI, 'zones': ['Z1', 'Z2']}]}}}
        receipt = self.process(tick_event)
        self.assertEqual(receipt['seating']['assignment'], {JIA: 'Z1', YI: 'Z2'})
        self.assertEqual(self.report('alt-map', 1)['seating']['assignment'],
                         {JIA: 'Z1', YI: 'Z2'})

    def test_tick_schema_rejects_illegal_shapes(self):
        good_create = make_create('schema')
        self.process(good_create)

        def expect_invalid(event):
            with self.assertRaises(Problem) as caught:
                self.process(event)
            self.assertEqual(caught.exception.args[0], 'INVALID_INPUT')

        # More than two future beats.
        three_future = [make_future([JIA, YI], BOTH) for _ in range(3)]
        expect_invalid(make_tick('schema', 'bad-future', 0, 0, [JIA, YI], BOTH,
                                 future=three_future))
        # RETUNE is not allowed inside a seating report.
        retune_action = {'kind': 'RETUNE', 'candidates': {'c': base_profile()}}
        expect_invalid(make_tick('schema', 'bad-retune', 0, 0, [JIA, YI], BOTH,
                                 action=retune_action))
        # Explicit occupancy alongside seating is rejected (counts derived).
        with_occupancy = make_tick('schema', 'bad-occ', 0, 0, [JIA, YI], BOTH)
        with_occupancy['input']['occupancy'] = {'Z1': 0, 'Z2': 0}
        expect_invalid(with_occupancy)
        # Unknown zone and duplicated attendance ids.
        expect_invalid(make_tick('schema', 'bad-zone', 0, 0, [JIA, YI],
                                {JIA: ['Z3'], YI: ['Z1', 'Z2']}))
        expect_invalid(make_tick('schema', 'bad-dup', 0, 0, [JIA, JIA],
                                {JIA: ['Z1', 'Z2']}))
        # Person not on the creation roster is a config reference error.
        expect_invalid(make_tick('schema', 'bad-person', 0, 0, ['zhou', YI],
                                {'zhou': ['Z1'], YI: ['Z2']}))
        # None of the rejected ticks advanced the scene.
        self.assertEqual(store.front(self.db, 'schema')[1:3], (0, 0))

    def test_seating_report_requires_seating_create_config(self):
        plain = make_create('plain')
        del plain['input']['seating']
        self.process(plain)
        event = make_tick('plain', 't0', 0, 0, [JIA, YI], BOTH)
        with self.assertRaises(Problem) as caught:
            self.process(event)
        self.assertEqual(caught.exception.args[0], 'INVALID_INPUT')
        self.assertEqual(store.front(self.db, 'plain')[1:3], (0, 0))

    def test_non_seating_run_scene_keeps_original_behavior(self):
        plain = make_create('legacy', n_beats=2)
        del plain['input']['seating']
        self.process(plain)
        # Classic occupancy tick without any seating block.
        legacy_tick = {
            'action': 'tick', 'scene': 'legacy', 'event': 't0',
            'expected_revision': 0, 'tick': 0,
            'input': {'f': 2, 'panel': True, 'occupancy': {'Z1': 0, 'Z2': 0},
                      'mic': True, 'health': {'A': 'KEEP', 'B': 'KEEP'},
                      'reset': {'A': False, 'B': False},
                      'profile_action': {'kind': 'KEEP'}}}
        receipt = self.process(legacy_tick)
        self.assertEqual(receipt['release'], 'READY')
        self.assertEqual(self.report('legacy', 1)['seating'], None)
        self.assertEqual(store.audit(self.db, 'legacy')['status'], 'OK')


class AuditTamperTests(SeatingHarness):
    def test_audit_recomputes_seating_and_plan_tables(self):
        scene = 'tamper'
        self.process(make_create(scene))
        self.process(make_tick(scene, 't0', 0, 0, [JIA, YI], BOTH))
        self.process(make_tick(scene, 't1', 1, 1, [JIA, YI], BOTH,
                               future=[make_future([JIA, YI], BOTH)]))
        self.assertEqual(store.audit(self.db, scene)['status'], 'OK')

        self.db.execute(
            "UPDATE seating SET data=? WHERE scene=? AND revision=2 AND person=?",
            (json.dumps({'beat': 1, 'zone': 'Z9', 'dose': 99}), scene, JIA))
        result = store.audit(self.db, scene)
        self.assertEqual((result['status'], result['table']),
                         ('AUDIT_DIFFERENCE', 'seating'))

        # Tamper the adopted plan of a second scene; audit must replay the
        # seating planner and catch the rehearsal evidence mismatch too.
        scene2 = 'tamper-plan'
        self.process(make_create(scene2))
        self.process(make_tick(scene2, 't0', 0, 0, [JIA, YI], BOTH,
                               future=[make_future([JIA, YI], BOTH)]))
        self.db.execute("UPDATE rehearsal SET data=? WHERE scene=? AND revision=1",
                        (json.dumps({'kind': 'bogus'}), scene2))
        result = store.audit(self.db, scene2)
        self.assertEqual((result['status'], result['table']),
                         ('AUDIT_DIFFERENCE', 'rehearsal'))


class SeatingFixtureTests(SeatingHarness):
    def test_checked_in_fixture_foresight_path_and_audit(self):
        fixture = Path(__file__).resolve().parents[1] / 'fixtures' / 'seating.json'
        events = json.loads(fixture.read_text(encoding='utf-8'))
        receipts = [self.process(event) for event in events]
        self.assertEqual([receipt['revision'] for receipt in receipts], [0, 1, 2, 3, 4])

        t0 = self.report('seating-demo', 1)
        self.assertEqual(seating_rows(t0)[JIA]['zone'], 'Z1')
        self.assertEqual(low_energies(t0), {('Z1', 'low'): 4, ('Z2', 'low'): 0})

        # The beat-1 sheet already knows beat 2 forces 甲 into Z1: the
        # confirmed beat-1 chart is the early swap, not the greedy keep.
        t1 = self.report('seating-demo', 2)
        self.assertEqual(t1['seating']['assignment'], {JIA: 'Z2', YI: 'Z1'})
        self.assertEqual({p: row['window'] for p, row in seating_rows(t1).items()},
                         {JIA: 4, YI: 4})
        self.assertEqual(t1['seating']['plan']['segment'][1]['assignment'],
                         {JIA: 'Z1', YI: 'Z2'})

        # Beat 2 real report: 甲 back in Z1 under the original field -> 8.
        t2 = self.report('seating-demo', 3)
        self.assertEqual(t2['seating']['assignment'], {JIA: 'Z1', YI: 'Z2'})
        self.assertEqual({p: row['window'] for p, row in seating_rows(t2).items()},
                         {JIA: 8, YI: 4})

        # Beat 3: beat 0 leaves the window; 甲 in Z1 still totals exactly 8.
        t3 = self.report('seating-demo', 4)
        self.assertEqual({p: row['window'] for p, row in seating_rows(t3).items()},
                         {JIA: 8, YI: 4})
        self.assertEqual(store.audit(self.db, 'seating-demo')['status'], 'OK')

        # Re-sending a successful fixture beat returns its original receipt.
        self.assertEqual(self.process(copy.deepcopy(events[1])), receipts[1])
        self.assertEqual(self.counts('seating-demo'), (8, 4, 5))


if __name__ == '__main__':
    unittest.main()
