import copy
import io
import json
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path

from foldhall import store
from foldhall.__main__ import main
from foldhall.input import Problem

SOURCES = ('A', 'B')
BANDS = ('low', 'high')
POINTS = ('A', 'B', 'Z1', 'Z2', 'M')


def entry(r, d, hr=0, hd=0):
    return {'low': {'r': r, 'd': d}, 'high': {'r': hr, 'd': hd}}


def silence():
    return entry(0, 0)


def full_profile():
    return {s: {b: {'r': 2, 'd': 0} for b in BANDS} for s in SOURCES}


def join_action(books, quota, allow=True, policy='POWER_FIRST'):
    return {'kind': 'JOIN_RETUNE', 'books': books, 'quota': quota,
            'allow_unproven': allow, 'policy': policy}


class JointRetune(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / 'hall.sqlite'
        self.db = self.enterContext(closing(store.connect(self.path)))
        store.initialize(self.db)

    # -- ticket scaffolding -------------------------------------------------
    def create(self, scene, N=8, k=None):
        event = {
            'action': 'create', 'scene': scene, 'event': 'create', 'expected_revision': 0,
            'mode': 'run', 'version': 1, 'N': N,
            'input': {
                'x': {p: 0 for p in POINTS}, 'h': 1, 'j': 1,
                'capacity': {'Z1': 2, 'Z2': 2},
                'limits': {z: {'low': {'min': 1, 'max': 16}, 'high': {'min': 0, 'max': 16}}
                           for z in ('Z1', 'Z2')},
                'W': 4, 'k': k or {'low': 0, 'high': 0},
                'profile': {s: {b: {'r': 0, 'd': 0} for b in BANDS} for s in SOURCES},
            }}
        store.process(self.db, 'run', event)

    def tick(self, scene, n, action, health=None, reset=None, f=2, event_id=None, mic=False):
        event = {
            'action': 'tick', 'scene': scene, 'event': event_id or f't{n}',
            'expected_revision': n, 'tick': n,
            'input': {'f': f, 'panel': False, 'occupancy': {'Z1': 0, 'Z2': 0}, 'mic': mic,
                      'health': health or {'A': 'KEEP', 'B': 'KEEP'},
                      'reset': reset or {'A': False, 'B': False},
                      'profile_action': action}}
        return store.process(self.db, 'run', event)

    def keep(self, n, action=None, health=None):
        return self.tick('hall', n, action or {'kind': 'KEEP'}, health=health)

    def ledger(self, scene='hall', revision=None):
        rows = store.report(self.db, scene, revision)['entities']
        return (rows['pair_ledger'][0] if rows['pair_ledger'] else None), rows

    def cli_tick(self, event, code=0):
        path = self.path.with_suffix('.json')
        path.write_text(json.dumps(event))
        output = io.StringIO()
        with redirect_stdout(output):
            result = main(['run', '--db', str(self.path), '--input', str(path)])
        self.assertEqual(result, code, output.getvalue())
        return json.loads(output.getvalue())

    # -- scenario one: single-cell ticket ----------------------------------
    def books_one(self):
        return ({'mute': silence()},
                {'b1': entry(1, 0), 'b2a': entry(2, 2), 'b2b': entry(2, 2, hr=1)})

    def test_one_cell_power_first_proves_cheapest_pair_only(self):
        self.create('hall')
        books = self.books_one()
        receipt = self.tick('hall', 0, join_action({'A': books[0], 'B': books[1]}, 1))
        self.assertEqual(receipt['pair']['selected'], ['mute', 'b1'])
        ledger, rows = self.ledger()
        self.assertEqual(ledger['cells_used'], 1)
        self.assertEqual(ledger['usable_pairs'], 1)
        self.assertEqual(ledger['excluded_pairs'], 0)
        self.assertEqual(ledger['open_pairs'], 2)
        self.assertFalse(ledger['optimal'])
        self.assertEqual(ledger['policy'], 'POWER_FIRST')
        blocks = {row['block_id']: row for row in rows['pair_block']}
        settled = [row for row in blocks.values() if row['cells']]
        self.assertEqual(len(settled), 1)
        self.assertEqual(settled[0]['verdict'], 'USABLE')
        # adopted profile drives the real emission and thermal ledger
        profile = rows['profile'][0]
        self.assertEqual(profile['status'], 'JOIN_SELECTED')
        self.assertEqual(profile['profile']['B']['low'], {'r': 1, 'd': 0})
        amps = {row['source']: row for row in rows['amplifier']}
        self.assertEqual((amps['A']['P'], amps['B']['P']), (0, 1))
        self.assertEqual(rows['release'][0]['status'], 'READY')

    def test_one_cell_coverage_first_signs_whole_book_via_bounds(self):
        self.create('hall')
        books = self.books_one()
        receipt = self.tick('hall', 0, join_action(
            {'A': books[0], 'B': books[1]}, 1, policy='COVERAGE_FIRST'))
        ledger, rows = self.ledger()
        self.assertEqual(ledger['cells_used'], 1)
        self.assertEqual(ledger['pairs_total'], 3)
        self.assertEqual(ledger['usable_pairs'], 3)
        self.assertEqual(ledger['excluded_pairs'], 0)
        self.assertEqual(ledger['open_pairs'], 0)
        self.assertTrue(ledger['optimal'])
        self.assertEqual(receipt['pair']['selected'], ['mute', 'b1'])
        block = rows['pair_block'][0]
        self.assertEqual(block['pairs'], 3)
        self.assertEqual(block['verdict'], 'USABLE')
        # the shared basis is recomputable: low energy range covers 1..4
        seat = block['basis']['seat']
        self.assertEqual(seat['Z1:low']['E_max'], 4)
        self.assertEqual(seat['Z1:low']['E_min'], 1)

    def test_unproven_optimality_requires_authorization_and_distinct_rejections(self):
        self.create('hall')
        books = self.books_one()
        with self.assertRaises(Problem) as ctx:
            self.tick('hall', 0, join_action(
                {'A': books[0], 'B': books[1]}, 1, allow=False))
        self.assertEqual(ctx.exception.args[0], 'QUOTA_EXHAUSTED')
        self.assertEqual(ctx.exception.args[1]['open_pairs'], 2)
        self.assertEqual(self.db.execute(
            "SELECT revision,next_tick FROM scene WHERE id='hall'").fetchone(), (0, 0))
        # fault both amplifiers: every entry drive-ineligible -> NO_FEASIBLE_PAIR
        with self.assertRaises(Problem) as ctx:
            self.tick('hall', 0, join_action(
                {'A': books[0], 'B': books[1]}, 100),
                health={'A': 'FAIL', 'B': 'FAIL'})
        self.assertEqual(ctx.exception.args[0], 'NO_FEASIBLE_PAIR')
        self.assertEqual(ctx.exception.args[1]['excluded_pairs'], 3)
        self.assertEqual(self.db.execute(
            "SELECT revision,next_tick FROM scene WHERE id='hall'").fetchone(), (0, 0))

    # -- scenario two: 81 x 81 books, 25 cells -----------------------------
    def books_81(self):
        book = {f'e{dl}-{dh}': entry(1, dl, 0, dh)
                for dl in range(9) for dh in range(9)}
        self.assertEqual(len(book), 81)
        return book

    def test_large_books_resolved_within_25_cells(self):
        self.create('hall', N=4)
        book = self.books_81()
        receipt = self.tick('hall', 0, join_action(
            {'A': book, 'B': book}, 25, policy='COVERAGE_FIRST'))
        ledger, rows = self.ledger()
        self.assertEqual(ledger['cells_used'], 25)
        self.assertEqual(ledger['pairs_total'], 6561)
        self.assertEqual(ledger['usable_pairs'], 4212)
        self.assertEqual(ledger['excluded_pairs'], 2349)
        self.assertEqual(ledger['open_pairs'], 0)
        self.assertTrue(ledger['optimal'])
        self.assertEqual(receipt['pair']['selected'], ['e0-0', 'e0-0'])
        cells = sum(row['cells'] for row in rows['pair_block'])
        self.assertEqual(cells, 25)
        # late-late block and opposite-phase early blocks are both excluded
        excluded = [row for row in rows['pair_block'] if row['verdict'] == 'EXCLUDED']
        self.assertEqual(sum(row['pairs'] for row in excluded), 2349)
        late_blocks = [row for row in excluded if row['pairs'] == 2025]
        self.assertEqual(len(late_blocks), 1)
        self.assertEqual(late_blocks[0]['basis']['seat']['Z1:low']['status'], 'FAIL')
        # every settled block verdict is recomputable from its basis
        for row in rows['pair_block']:
            if row['cells']:
                self.assertIn('basis', row)
                for zone in ('Z1', 'Z2'):
                    self.assertLessEqual(row['basis']['seat'][f'{zone}:low']['E_min'],
                                         row['basis']['seat'][f'{zone}:low']['E_max'])

    def test_pairwise_budget_cannot_deliver_the_large_ticket(self):
        self.create('hall', N=4)
        book = self.books_81()
        # power-first settles blocks in power order but the 25-cell ticket
        # cannot reach all 64 leaf blocks, so whole-book optimality stays open
        receipt = self.tick('hall', 0, join_action(
            {'A': book, 'B': book}, 25, allow=True, policy='POWER_FIRST'))
        self.assertFalse(receipt['pair']['optimal'])
        ledger, _ = self.ledger()
        self.assertEqual(ledger['cells_used'], 25)
        self.assertGreater(ledger['open_pairs'], 0)
        self.assertLess(ledger['cells_used'], ledger['pairs_total'])
        # a one-cell ticket proves only the cheapest block and stops
        self.create('strict1', N=4)
        receipt = self.tick('strict1', 0, join_action(
            {'A': book, 'B': book}, 1, allow=True, policy='POWER_FIRST'))
        ledger, _ = self.ledger('strict1')
        self.assertEqual(ledger['cells_used'], 1)
        self.assertGreater(ledger['open_pairs'], 6000)
        # without the authorization the unproven ticket cannot advance
        self.create('strict', N=4)
        with self.assertRaises(Problem) as ctx:
            self.tick('strict', 0, join_action(
                {'A': book, 'B': book}, 25, allow=False, policy='POWER_FIRST'))
        self.assertEqual(ctx.exception.args[0], 'QUOTA_EXHAUSTED')
        self.assertEqual(self.db.execute(
            "SELECT revision FROM scene WHERE id='strict'").fetchone(), (0,))

    def test_late_late_and_opposite_phase_pairs_are_excluded(self):
        self.create('hall', N=4)
        book = self.books_81()
        self.tick('hall', 0, join_action({'A': book, 'B': book}, 25,
                                         policy='COVERAGE_FIRST'))
        _, rows = self.ledger()

        def low_delay(entry_id):
            return int(entry_id.split('e')[1].split('-')[0])

        def blocks_touching(dl_a, dl_b):
            return [row for row in rows['pair_block']
                    if any(low_delay(i) == dl_a for i in row['a_entries'])
                    and any(low_delay(j) == dl_b for j in row['b_entries'])]

        # both delays >= 4: every arrival misses the 4 ms window, zero energy
        for dl_a, dl_b in ((5, 5), (4, 8), (8, 4)):
            touched = blocks_touching(dl_a, dl_b)
            self.assertTrue(touched)
            self.assertTrue(all(row['verdict'] == 'EXCLUDED' for row in touched))
        # both early but two phase steps apart: full vector cancellation
        for dl_a, dl_b in ((0, 2), (1, 3), (3, 1)):
            touched = blocks_touching(dl_a, dl_b)
            self.assertTrue(touched)
            self.assertTrue(all(row['verdict'] == 'EXCLUDED' for row in touched))
        # in-phase early arrivals pass the low-band floor
        self.assertTrue(all(row['verdict'] == 'USABLE'
                            for row in blocks_touching(0, 0)))

    # -- scenario three: loaded hall, thermal locks, faults and audit ------
    def test_loaded_hall_selection_heat_and_replay(self):
        self.create('hall', N=8)
        # ordinary tick: A drives the full profile from cold, B stays silent
        warm = {s: {b: {'r': 0, 'd': 0} for b in BANDS} for s in SOURCES}
        warm['A'] = {b: {'r': 2, 'd': 0} for b in BANDS}
        self.keep(0, {'kind': 'SET', 'profile': warm})
        _, rows = self.ledger(revision=1)
        heat = {row['source']: row['Q_after'] for row in rows['amplifier']}
        self.assertEqual(heat, {'A': 8, 'B': 0})

        # tick 1: both books offer only full-profile or silence; A would lock
        books = {s: {'full': entry(2, 0, 2, 0), 'mute': silence()} for s in SOURCES}
        receipt = self.tick('hall', 1, join_action(books, 1000))
        self.assertEqual(receipt['pair']['selected'], ['mute', 'full'])
        _, rows = self.ledger(revision=2)
        heat = {row['source']: row['Q_after'] for row in rows['amplifier']}
        self.assertEqual(heat, {'A': 4, 'B': 8})
        locks = {row['source']: row['new_lock'] for row in rows['amplifier']}
        self.assertEqual(locks, {'A': False, 'B': False})

        # reopen the database and replay the same ticket shape on the next beat
        with closing(store.connect(self.path)) as reopened:
            self.assertEqual(store.audit(reopened, 'hall')['status'], 'OK')
        receipt2 = self.tick('hall', 2, join_action(
            copy.deepcopy(books), 1000))
        self.assertEqual(receipt2['pair']['selected'], ['full', 'mute'])
        _, rows = self.ledger(revision=3)
        heat = {row['source']: row['Q_after'] for row in rows['amplifier']}
        self.assertEqual(heat, {'A': 8, 'B': 4})

        # both machines fail: no usable combination, revision stays put
        before = store.report(self.db, 'hall')
        with self.assertRaises(Problem) as ctx:
            self.tick('hall', 3, join_action(copy.deepcopy(books), 1000),
                      health={'A': 'FAIL', 'B': 'FAIL'})
        self.assertEqual(ctx.exception.args[0], 'NO_FEASIBLE_PAIR')
        self.assertEqual(store.report(self.db, 'hall'), before)

        # resending the last successful ticket returns the original receipt
        resent = self.tick('hall', 2, join_action(copy.deepcopy(books), 1000))
        self.assertEqual(resent, receipt2)

        # audit replays every committed beat, including both joint selections
        audit = store.audit(self.db, 'hall')
        self.assertEqual(audit['status'], 'OK')
        self.assertEqual(audit['events'], 4)
        _, rows = self.ledger(revision=3)
        self.assertEqual(len(rows['pair_ledger']), 1)

    def test_microphone_loop_is_judged_on_its_own_path(self):
        # k=1 and co-located sources: in-phase pairs drive L2 >= 1 at the mic
        # and must be excluded, while anti-phase pairs cancel there and pass.
        self.create('mic', N=4, k={'low': 1, 'high': 1})
        book = self.books_81()
        self.tick('mic', 0, join_action({'A': book, 'B': book}, 100,
                                        policy='COVERAGE_FIRST'), mic=True)
        ledger, rows = self.ledger('mic')
        self.assertEqual(ledger['usable_pairs'], 810)
        self.assertEqual(ledger['excluded_pairs'], 6561 - 810)
        loop_status = {row['block_id']: row['basis']['loop']['low']['status']
                       for row in rows['pair_block'] if row['cells']}
        self.assertIn('FAIL', loop_status.values())
        # with the gate OFF the same books fall back to seat-only verdicts
        self.create('quiet', N=4, k={'low': 1, 'high': 1})
        self.tick('quiet', 0, join_action({'A': book, 'B': book}, 100,
                                          policy='COVERAGE_FIRST'), mic=False)
        ledger, rows = self.ledger('quiet')
        self.assertEqual(ledger['usable_pairs'], 4212)
        self.assertTrue(all(row['basis']['loop']['low']['status'] == 'GATE_OFF'
                            for row in rows['pair_block'] if row['cells']))

    def test_proven_optimal_does_not_need_authorization(self):
        self.create('hall', N=4)
        # one block covers the whole ticket: optimality is proven within quota,
        # so the ticket advances even without the unproven-optimality waiver
        books = {'A': {'mute': silence()}, 'B': {'b1': entry(1, 0)}}
        receipt = self.tick('hall', 0, join_action(books, 1, allow=False))
        self.assertTrue(receipt['pair']['optimal'])
        self.assertEqual(receipt['pair']['selected'], ['mute', 'b1'])
        self.assertEqual(self.db.execute(
            "SELECT revision FROM scene WHERE id='hall'").fetchone(), (1,))

    def test_tie_break_follows_entry_ids_and_power(self):
        self.create('hall', N=4)
        books = {'A': {'mute': silence(), 'zA': silence(), 'aA': silence()},
                 'B': {'z9': entry(1, 0), 'a1': entry(1, 0), 'm2': entry(1, 0)}}
        receipt = self.tick('hall', 0, join_action(books, 100, policy='POWER_FIRST'))
        # equal power everywhere: ASCII-minimum A id, then ASCII-minimum B id
        self.assertEqual(receipt['pair']['selected'], ['aA', 'a1'])

    def test_block_verdicts_recompute_from_single_source_evidence(self):
        from fractions import Fraction
        from foldhall import propagation
        self.create('hall', N=4)
        book = self.books_81()
        self.tick('hall', 0, join_action({'A': book, 'B': book}, 25,
                                         policy='COVERAGE_FIRST'))
        _, rows = self.ledger()
        entries = {(row['source'], row['entry_id']): row for row in rows['pair_entry']}
        settled = [row for row in rows['pair_block'] if row['cells']]
        self.assertEqual(len(settled), 25)
        for block in settled:
            for zone in ('Z1', 'Z2'):
                for band in ('low', 'high'):
                    key = f'{zone}:{band}'
                    avs = {tuple(entries[('A', i)]['seat'][key])
                           for i in block['a_entries']}
                    bvs = {tuple(entries[('B', j)]['seat'][key])
                           for j in block['b_entries']}
                    energies = [propagation.energy((x[0] + y[0], x[1] + y[1]))
                                for x in avs for y in bvs]
                    basis = block['basis']['seat'][key]
                    self.assertEqual(Fraction(basis['E_min']), min(energies))
                    self.assertEqual(Fraction(basis['E_max']), max(energies))

    def test_legacy_retune_remains_unchanged(self):
        self.create('hall', N=4)
        candidates = {
            'idle': {s: {b: {'r': 0, 'd': 0} for b in BANDS} for s in SOURCES},
            'one': {'A': {'low': {'r': 1, 'd': 0}, 'high': {'r': 0, 'd': 0}},
                    'B': {b: {'r': 0, 'd': 0} for b in BANDS}},
        }
        receipt = self.tick('hall', 0, {'kind': 'RETUNE', 'candidates': candidates})
        self.assertEqual(receipt['selected'], 'one')
        _, rows = self.ledger()
        self.assertEqual(rows['pair_entry'], [])
        self.assertEqual(rows['pair_ledger'], [])
        self.assertTrue(rows['candidate'])

    def test_input_validation_for_join_ticket(self):
        self.create('hall', N=4)
        good = join_action({'A': {'mute': silence()}, 'B': {'mute': silence()}}, 1)
        ok = dict(good)
        ok['quota'] = -1
        with self.assertRaises(Problem):
            self.tick('hall', 0, ok)
        too_many = {f'e{i}': silence() for i in range(129)}
        with self.assertRaises(Problem):
            self.tick('hall', 0, join_action({'A': too_many, 'B': {'mute': silence()}}, 1))
        bad_policy = dict(good)
        bad_policy['policy'] = 'WHATEVER'
        with self.assertRaises(Problem):
            self.tick('hall', 0, bad_policy)
        # nothing was committed by the rejected tickets
        self.assertEqual(self.db.execute(
            "SELECT count(*) FROM event WHERE scene='hall'").fetchone(), (1,))


if __name__ == '__main__':
    unittest.main()
