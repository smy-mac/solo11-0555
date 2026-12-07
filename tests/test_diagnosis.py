import copy
import io
import json
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from fractions import Fraction
from itertools import product
from pathlib import Path

from foldhall import diagnosis, store
from foldhall.__main__ import main
from foldhall.input import Problem, wire

ROOT = Path(__file__).resolve().parents[1]


def profile(r_a, r_b, d_b=0):
    return {'A': {'low': {'r': r_a, 'd': 0}, 'high': {'r': 0, 'd': 0}},
            'B': {'low': {'r': r_b, 'd': d_b}, 'high': {'r': 0, 'd': 0}}}


def amp(heat, fault, locked):
    return {'Q': heat, 'fault': fault, 'locked': locked}


HALL = {'x': {point: 0 for point in ('A', 'B', 'Z1', 'Z2', 'M')}, 'h': 1, 'j': 1}

OPENING_STATES = [
    {'id': 'AF', 'cause': 'A_FAULT',
     'amplifiers': {'A': amp(0, True, False), 'B': amp(0, False, False)}},
    {'id': 'AL', 'cause': 'A_LOCK',
     'amplifiers': {'A': amp(10, False, True), 'B': amp(0, False, False)}},
    {'id': 'BF', 'cause': 'B_FAULT',
     'amplifiers': {'A': amp(0, False, False), 'B': amp(0, True, False)}},
    {'id': 'BL', 'cause': 'B_LOCK',
     'amplifiers': {'A': amp(0, False, False), 'B': amp(10, False, True)}},
]

SILENT = {'id': 'SILENT', 'profile': profile(0, 0),
          'reset': {'A': False, 'B': False}}
PROBE = {'id': 'PROBE', 'profile': profile(1, 2),
         'reset': {'A': False, 'B': False}}
RESET_A = {'id': 'R_A', 'profile': profile(1, 1),
           'reset': {'A': True, 'B': False}}
RESET_B = {'id': 'R_B', 'profile': profile(1, 1),
           'reset': {'A': False, 'B': True}}
RESET_AB = {'id': 'R_AB', 'profile': profile(1, 1),
            'reset': {'A': True, 'B': True}}
FINAL = {'id': 'FINAL', 'profile': profile(1, 2, 1),
         'reset': {'A': False, 'B': True}}

FOUR_BEAT_MOVES = [[SILENT, PROBE], [SILENT], [RESET_A, RESET_B, RESET_AB], [FINAL]]
THREE_BEAT_MOVES = [[SILENT, PROBE], [SILENT], [RESET_A, RESET_B]]


def issue_event(ticket, moves, beats, principle='EARLY', ceiling=5):
    return {'action': 'issue', 'ticket': ticket,
            'input': {'hall': HALL, 'curtain': 0, 'panel': False, 'W': 4,
                      'ceiling': ceiling, 'states': copy.deepcopy(OPENING_STATES),
                      'moves': copy.deepcopy(moves), 'beats': beats,
                      'principle': principle}}


def reading_event(ticket, event_id, beat, move, energy):
    return {'action': 'reading', 'ticket': ticket, 'event': event_id,
            'input': {'beat': beat, 'move': move, 'energy': energy}}


def plan_for(event):
    spec = {'ticket': event['ticket'], **diagnosis.validate(event)['input']}
    return spec, diagnosis.plan(spec)


class PlannerTests(unittest.TestCase):
    def test_early_principle_probes_first_and_confirms_in_three_beats(self):
        spec, node = plan_for(issue_event('diag-early', FOUR_BEAT_MOVES, 4, 'EARLY'))
        self.assertEqual(node['move'], 'PROBE')
        self.assertEqual(diagnosis._leading_silent(node), 0)
        self.assertEqual(node['vector'],
                         {'A_FAULT': 3, 'A_LOCK': 3, 'B_FAULT': 3, 'B_LOCK': 3})
        # First reading partitions the hall by the dead amplifier.
        self.assertEqual(sorted(node['branches']), [1, 4])
        b_side = node['branches'][1]['branches'][0]
        a_side = node['branches'][4]['branches'][0]
        self.assertEqual(b_side['move'], 'R_AB')
        self.assertEqual(a_side['move'], 'R_A')
        # Fault reads 1, original thermal lock reads 4 at the reset beat.
        self.assertEqual(b_side['branches'][1]['cause'], 'B_FAULT')
        self.assertEqual(b_side['branches'][4]['cause'], 'B_LOCK')
        self.assertEqual(a_side['branches'][1]['cause'], 'A_FAULT')
        self.assertEqual(a_side['branches'][4]['cause'], 'A_LOCK')

    def test_quiet_principle_keeps_two_silent_beats_and_uses_fourth(self):
        spec, node = plan_for(issue_event('diag-quiet', FOUR_BEAT_MOVES, 4, 'QUIET'))
        self.assertEqual(node['move'], 'SILENT')
        self.assertEqual(diagnosis._leading_silent(node), 2)
        beat1 = node['branches'][0]
        self.assertEqual(beat1['move'], 'SILENT')
        beat2 = beat1['branches'][0]
        self.assertEqual(beat2['move'], 'R_A')
        # A thermal lock is settled on the spot; the rest survive to beat 4.
        self.assertEqual(beat2['branches'][4]['cause'], 'A_LOCK')
        final = beat2['branches'][1]
        self.assertEqual(final['move'], 'FINAL')
        self.assertEqual({reading: leaf['cause']
                          for reading, leaf in final['branches'].items()},
                         {1: 'B_FAULT', 4: 'A_FAULT', 5: 'B_LOCK'})
        self.assertEqual(node['vector'],
                         {'A_LOCK': 3, 'A_FAULT': 4, 'B_FAULT': 4, 'B_LOCK': 4})

    def test_quiet_and_early_receipts_show_different_guarantees(self):
        spec_early, early = plan_for(issue_event('a', FOUR_BEAT_MOVES, 4, 'EARLY'))
        spec_quiet, quiet = plan_for(issue_event('b', FOUR_BEAT_MOVES, 4, 'QUIET'))
        early_receipt = diagnosis.issue_receipt(spec_early, early)
        quiet_receipt = diagnosis.issue_receipt(spec_quiet, quiet)
        self.assertEqual(early_receipt['confirmation'],
                         {'beat': early['vector'], 'leading_silent_beats': 0})
        self.assertEqual(quiet_receipt['confirmation'],
                         {'beat': quiet['vector'], 'leading_silent_beats': 2})

    def test_silent_opening_with_both_reset_is_indistinguishable(self):
        forbidden = [[SILENT], [SILENT], [RESET_AB], [FINAL]]
        with self.assertRaises(Problem) as caught:
            plan_for(issue_event('diag-hybrid', forbidden, 4))
        self.assertEqual(caught.exception.args[0], 'NO_FEASIBLE_POLICY')

    def test_three_beat_ticket_adapts_the_reset_to_the_first_reading(self):
        spec, node = plan_for(issue_event('diag-three', THREE_BEAT_MOVES, 3))
        self.assertEqual(node['move'], 'PROBE')
        self.assertEqual(node['branches'][1]['branches'][0]['move'], 'R_B')
        self.assertEqual(node['branches'][4]['branches'][0]['move'], 'R_A')
        for branch in node['branches'].values():
            decision = branch['branches'][0]
            self.assertEqual(sorted(decision['branches']), [1, 4])
            self.assertTrue(all(child['kind'] == 'leaf'
                                for child in decision['branches'].values()))

    def test_no_fixed_three_beat_table_separates_all_four_causes(self):
        spec, _ = plan_for(issue_event('diag-fixed', THREE_BEAT_MOVES, 3))

        def distinguishes(sequence):
            belief = {
                item['id']: (item['cause'], copy.deepcopy(item['amplifiers']))
                for item in spec['states']}
            for move in sequence:
                signatures, seen = {}, {}
                for state_id, (cause, amplifiers) in list(belief.items()):
                    energy, after = diagnosis.simulate(spec, amplifiers, move)
                    signature = (wire(energy), diagnosis._amp_key(after))
                    if signature in seen and seen[signature] != cause:
                        return False
                    seen[signature] = cause
                    signatures[state_id] = (cause, after)
                belief = signatures
            return len({cause for cause, _ in belief.values()}) == 1

        choices = [range(len(options)) for options in THREE_BEAT_MOVES]
        self.assertFalse(any(
            distinguishes([THREE_BEAT_MOVES[beat][index]
                           for beat, index in enumerate(indices)])
            for indices in product(*choices)))

    def test_silent_first_three_beat_ticket_is_rejected(self):
        moves = [[SILENT], [SILENT], [RESET_A, RESET_B]]
        with self.assertRaises(Problem) as caught:
            plan_for(issue_event('diag-mute', moves, 3))
        self.assertEqual(caught.exception.args[0], 'NO_FEASIBLE_POLICY')

    def test_ceiling_rejects_a_ticket_with_no_safe_trial(self):
        spec, _ = plan_for(issue_event('diag-low', THREE_BEAT_MOVES, 3))
        with self.assertRaises(Problem) as caught:
            diagnosis.plan({**spec, 'ceiling': 0})
        self.assertEqual(caught.exception.args[0], 'NO_FEASIBLE_POLICY')

    def test_planner_only_uses_moves_safe_for_every_live_state(self):
        spec, node = plan_for(issue_event('diag-safe', THREE_BEAT_MOVES, 3))
        # Walk every policy edge and re-check the ceiling against every
        # candidate state that can reach that edge.
        def walk(tree, candidates):
            if tree['kind'] == 'leaf':
                return
            move = next(option for option in spec['moves'][tree['beat']]
                        if option['id'] == tree['move'])
            grouped = {}
            for state_id, (cause, amplifiers) in candidates.items():
                energy, after = diagnosis.simulate(spec, amplifiers, move)
                self.assertLessEqual(energy, Fraction(spec['ceiling']))
                grouped.setdefault(energy, {})[state_id] = (cause, after)
            for energy, child in tree['branches'].items():
                walk(child, grouped[Fraction(energy)])
        initial = {item['id']: (item['cause'], copy.deepcopy(item['amplifiers']))
                   for item in spec['states']}
        walk(node, initial)

    def test_same_reading_history_recommends_one_deterministic_move(self):
        spec, first = plan_for(issue_event('diag-det', THREE_BEAT_MOVES, 3))
        _, second = plan_for(issue_event('diag-det', THREE_BEAT_MOVES, 3))
        self.assertEqual(json.dumps(first, sort_keys=True),
                         json.dumps(second, sort_keys=True))

    def test_merged_lock_histories_are_detected_directly(self):
        # After two silent beats and a both-source reset, the two original
        # locks share amplifier states and the 0,0,4 reading history.
        spec, _ = plan_for(issue_event('diag-merge', FOUR_BEAT_MOVES, 4))
        initial = {item['id']: (item['cause'], copy.deepcopy(item['amplifiers']))
                   for item in spec['states']}
        belief = initial
        for move in (SILENT, SILENT, RESET_AB):
            belief = {state_id: (cause, diagnosis.simulate(spec, amp, move)[1])
                      for state_id, (cause, amp) in belief.items()}
        keys = {diagnosis._amp_key(amplifier) for _, amplifier in belief.values()}
        lock_keys = {diagnosis._amp_key(belief['AL'][1]),
                     diagnosis._amp_key(belief['BL'][1])}
        self.assertEqual(len(lock_keys), 1)
        self.assertIn(next(iter(lock_keys)), keys)


class TicketFlowTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / 'hall.sqlite'
        self.db = self.enterContext(closing(store.connect(self.path)))
        store.initialize(self.db)
        self.event = issue_event('diag-three', THREE_BEAT_MOVES, 3)
        self.spec, self.node = plan_for(self.event)

    def cli(self, command, *args, code=0):
        output = io.StringIO()
        with redirect_stdout(output):
            result = main([command, '--db', str(self.path), *map(str, args)])
        self.assertEqual(result, code, output.getvalue())
        return json.loads(output.getvalue())

    def event_cli(self, event, code=0):
        path = self.path.with_suffix('.json')
        path.write_text(json.dumps(event))
        return self.cli('diagnose', '--input', path, code=code)

    def submit(self, event_id, beat, move, energy, code=None):
        event = reading_event('diag-three', event_id, beat, move, energy)
        if code is None:
            return diagnosis.submit_reading(self.db, event)
        with self.assertRaises(Problem) as caught:
            diagnosis.submit_reading(self.db, event)
        self.assertEqual(caught.exception.args[0], code)

    def test_issue_receipt_and_query_through_cli(self):
        receipt = self.event_cli(self.event)
        self.assertEqual(receipt['status'], 'ISSUED')
        self.assertEqual(receipt['policy']['move'], 'PROBE')
        queried = self.cli('diagnosis', '--ticket', 'diag-three')
        self.assertEqual(queried['status'], 'OPEN')
        self.assertEqual(queried['remaining_causes'],
                         ['A_FAULT', 'A_LOCK', 'B_FAULT', 'B_LOCK'])
        self.assertEqual(queried['readings'], [])

    def test_duplicate_ticket_and_unknown_ticket_are_rejected(self):
        self.event_cli(self.event)
        self.assertEqual(self.event_cli(self.event, code=2)['error'], 'TICKET_EXISTS')
        self.assertEqual(self.cli('diagnosis', '--ticket', 'missing', code=2)['error'],
                         'TICKET_NOT_FOUND')

    def test_full_b_lock_sequence_with_rejects_and_replay(self):
        diagnosis.process(self.db, self.event)
        first = self.submit('e0', 0, 'PROBE', 1)
        self.assertEqual(first['status'], 'OPEN')
        self.assertEqual(first['remaining_causes'], ['B_FAULT', 'B_LOCK'])
        self.assertEqual(self.submit_cli_query()['remaining_causes'],
                         ['B_FAULT', 'B_LOCK'])

        # Close and reopen the library before the next beat.
        self.db.close()
        with closing(store.connect(self.path)) as reopened:
            second = diagnosis.submit_reading(
                reopened, reading_event('diag-three', 'e1', 1, 'SILENT', 0))
            self.assertEqual(second['remaining_causes'], ['B_FAULT', 'B_LOCK'])

            # The agreed beat-three action is the B reset only.
            with self.assertRaises(Problem) as wrong_move:
                diagnosis.submit_reading(
                    reopened, reading_event('diag-three', 'e2-wrong-move', 2, 'R_A', 4))
            self.assertEqual(wrong_move.exception.args[0], 'MOVE_MISMATCH')
            with self.assertRaises(Problem) as wrong_energy:
                diagnosis.submit_reading(
                    reopened, reading_event('diag-three', 'e2-wrong-energy', 2, 'R_B', 2))
            self.assertEqual(wrong_energy.exception.args[0], 'READING_IMPOSSIBLE')
            stored = reopened.execute(
                'SELECT event_id,beat,move,energy FROM diag_reading ORDER BY beat').fetchall()
            self.assertEqual(stored, [('e0', 0, 'PROBE', '1'), ('e1', 1, 'SILENT', '0')])

            confirmed = diagnosis.submit_reading(
                reopened, reading_event('diag-three', 'e2', 2, 'R_B', 4))
            self.assertEqual(confirmed['status'], 'CONFIRMED')
            self.assertEqual(confirmed['cause'], 'B_LOCK')
            self.assertEqual(confirmed['remaining_causes'], ['B_LOCK'])

            # Re-sending the first beat's original report returns its receipt
            # without changing the confirmed conclusion.
            replay = diagnosis.submit_reading(
                reopened, reading_event('diag-three', 'e0', 0, 'PROBE', 1))
            self.assertEqual(replay, first)
            self.assertEqual(diagnosis.query(reopened, 'diag-three')['remaining_causes'],
                             ['B_LOCK'])

    def submit_cli_query(self):
        return diagnosis.query(self.db, 'diag-three')

    def test_beat_mismatch_and_complete_ticket_guards(self):
        diagnosis.process(self.db, self.event)
        self.submit('e0', 0, 'PROBE', 1)
        self.submit('late', 2, 'R_B', 4, code='BEAT_MISMATCH')
        self.submit('e1', 1, 'SILENT', 0)
        self.submit('e2', 2, 'R_B', 4)
        self.submit('extra', 2, 'R_B', 4, code='TICKET_COMPLETE')

    def test_replay_conflict_keeps_the_original_receipt(self):
        diagnosis.process(self.db, self.event)
        self.submit('e0', 0, 'PROBE', 1)
        altered = reading_event('diag-three', 'e0', 0, 'PROBE', 4)
        try:
            diagnosis.submit_reading(self.db, altered)
        except Problem as caught:
            self.assertEqual(caught.args[0], 'EVENT_CONFLICT')
        else:
            self.fail('EVENT_CONFLICT not raised')
        # The rolled-back conflict must not poison the connection's next write.
        follow_up = self.submit('e1', 1, 'SILENT', 0)
        self.assertEqual(follow_up['remaining_causes'], ['B_FAULT', 'B_LOCK'])
        self.assertEqual(self.db.execute(
            'SELECT count(*) FROM diag_reading').fetchone(), (2,))
        # Issuing a second ticket on the same connection also works.
        second = issue_event('diag-other', THREE_BEAT_MOVES, 3)
        self.assertEqual(diagnosis.process(self.db, second)['status'], 'ISSUED')

    def test_diagnosis_tables_never_touch_joint_scene_history(self):
        diagnosis.process(self.db, self.event)
        self.submit('e0', 0, 'PROBE', 1)
        tables = {row[0] for row in self.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertIn('diag_ticket', tables)
        self.assertIn('diag_reading', tables)
        for table in ('scene', 'event', 'amplifier', 'emission', 'seat'):
            self.assertEqual(self.db.execute(f'SELECT count(*) FROM {table}').fetchone(), (0,))
        # Ordinary joint processing still works on the same database.
        scene = {'action': 'create', 'scene': 'joint-keep', 'event': 'create',
                 'expected_revision': 0, 'mode': 'drive', 'version': 1, 'N': 1,
                 'input': {'profile': {
                     'A': {'low': {'r': 1, 'd': 0}, 'high': {'r': 0, 'd': 0}},
                     'B': {'low': {'r': 0, 'd': 0}, 'high': {'r': 0, 'd': 0}}}}}
        store.process(self.db, 'drive', scene)
        self.assertEqual(self.db.execute(
            "SELECT count(*) FROM diag_ticket").fetchone(), (1,))

    def test_rejected_ticket_writes_nothing(self):
        moves = [[SILENT], [SILENT], [RESET_A, RESET_B]]
        event = issue_event('diag-reject', moves, 3)
        with self.assertRaises(Problem):
            diagnosis.process(self.db, event)
        self.assertIsNone(self.db.execute(
            'SELECT 1 FROM diag_ticket WHERE id=?', ('diag-reject',)).fetchone())
        self.assertEqual(self.cli('diagnosis', '--ticket', 'diag-reject', code=2)['error'],
                         'TICKET_NOT_FOUND')

    def test_invalid_events_are_refused(self):
        bad_ticket = issue_event('bad!', THREE_BEAT_MOVES, 3)
        with self.assertRaises(Problem):
            diagnosis.validate(bad_ticket)
        bad_reading = reading_event('diag-three', 'e0', 0, 'PROBE', True)
        with self.assertRaises(Problem):
            diagnosis.validate(bad_reading)
        unknown_action = {'action': 'destroy', 'ticket': 'diag-three', 'input': {}}
        with self.assertRaises(Problem):
            diagnosis.validate(unknown_action)
        # Health actions are fixed at KEEP; extra health payloads are rejected.
        extra = copy.deepcopy(self.event)
        extra['input']['moves'][0][1]['health'] = {'A': 'KEEP', 'B': 'KEEP'}
        with self.assertRaises(Problem):
            diagnosis.validate(extra)


if __name__ == '__main__':
    unittest.main()
