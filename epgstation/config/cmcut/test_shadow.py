"""Run with python3 -m unittest discover -s epgstation/config/cmcut."""
import unittest

from cm_shadow import (POLICY, build_shadow, extract_window_features,
                       interval_confidence, propose_snap, sidecar_path,
                       snap_candidates)


def buckets(n=180, logo=0.0, sub=2):
    return [dict(t=10 * i, logo=logo, sub=sub, cm=False) for i in range(n)]


class ShadowTest(unittest.TestCase):
    def test_policy_tokubo_keep_teikyo_cut(self):
        self.assertIn('tokubo', POLICY['keep'])
        self.assertIn('teikyo', POLICY['cut'])
        self.assertIn('特報', POLICY['notes_ja'])
        self.assertIn('提供', POLICY['notes_ja'])

    def test_confidence_high_for_clean_break_low_for_logo(self):
        clean, _ = interval_confidence([300, 390], buckets(), 1800)
        dirty, _ = interval_confidence([300, 390], buckets(logo=0.14, sub=14),
                                       1800)
        self.assertGreater(clean, 0.8)
        self.assertLess(dirty, clean - 0.3)
        protected, terms = interval_confidence([300, 390], buckets(), 1800,
                                               protected=True)
        self.assertAlmostEqual(clean - protected, 0.20, places=6)
        self.assertIn('protected_penalty', terms)

    def test_snap_candidates_need_silence_and_scene(self):
        sil = [[302.0, 303.0]]
        self.assertEqual(snap_candidates(sil, [[302.5, 0.8]])[0][0], 302.5)
        self.assertFalse(snap_candidates(sil, [[302.5, 0.3]]))   # scene weak
        self.assertFalse(snap_candidates([], [[302.5, 0.8]]))    # no silence
        self.assertFalse(snap_candidates([[302.0, 302.2]],
                                         [[302.1, 0.8]]))        # silence short

    def test_propose_shrink_only_never_expands(self):
        intervals = [[300, 390]]
        cands = {(0, 'start'): [(297.0, 0.9)],   # expand: must be ignored
                 (0, 'end'): [(387.0, 0.9)]}     # shrink: proposed
        proposed, props = propose_snap(intervals, 1800, cands)
        self.assertEqual(proposed, [[300, 387.0]])
        self.assertEqual(props[(0, 'start')]['status'], 'no_shrink_candidate')
        self.assertEqual(props[(0, 'end')]['move_seconds'], -3.0)
        self.assertEqual(intervals, [[300, 390]])  # input untouched

    def test_propose_stay_tolerance_and_min_len_guard(self):
        _, props = propose_snap([[300, 390]], 1800,
                                {(0, 'start'): [(301.0, 0.9)]})
        self.assertEqual(props[(0, 'start')]['status'],
                         'stay_within_tolerance')
        proposed, props = propose_snap([[300, 313]], 1800,
                                       {(0, 'end'): [(309.5, 0.9)]})
        self.assertEqual(proposed, [[300, 313]])
        self.assertEqual(props[(0, 'end')]['status'],
                         'candidate_blocked_by_guard')

    def test_build_shadow_queue_policy_and_nonfatal_provider(self):
        def boom(t):
            raise RuntimeError('ffmpeg gone')
        shadow = build_shadow(
            1800, buckets(), [[300, 390], [1500, 1800]],
            [[306, 390], [1500, 1800]],
            [{'reason': 'possible_card', 'protected': [1500, 1506]}],
            [[0, 306], [390, 1500]],
            feature_provider=boom, source_name='x.ts')
        self.assertEqual(shadow['mode'], 'shadow_only_not_applied')
        self.assertFalse(shadow['snap_applied'])
        self.assertTrue(shadow['errors'])  # recorded, not raised
        queue = shadow['boundary_queue']
        kinds = {(q['t'], q['kind'], q['source']) for q in queue}
        self.assertIn((306, 'start', 'final'), kinds)
        self.assertIn((300, 'start', 'candidate'), kinds)
        self.assertIn((1506, 'end', 'protected'), kinds)
        self.assertNotIn((1800, 'end', 'final'), kinds)  # tail edge excluded
        for q in queue:
            self.assertEqual(q['teacher']['status'], 'pending')
            self.assertEqual(q['strip']['frames'], 13)
        start = next(q for q in queue if q['t'] == 306)
        self.assertEqual((start['current_before'], start['current_after']),
                         ('keep', 'cut'))
        self.assertEqual(start['mp4_t'], 306)
        self.assertEqual(len(shadow['interval_confidence']), 2)
        self.assertEqual(shadow['summary']['boundaries_queued'], len(queue))

    def test_build_shadow_with_features_records_move(self):
        def provider(t):
            return {'silences': [[t - 3.5, t - 2.5]],
                    'scenes': [[t - 3.0, 0.8]]}
        shadow = build_shadow(1800, buckets(), [[300, 390]], [[300, 390]],
                              [], [[0, 300], [390, 1800]],
                              feature_provider=provider)
        # start boundary: candidate at 297 would expand -> not proposed;
        # end boundary: candidate at 387 shrinks -> proposed, not applied.
        self.assertEqual(shadow['snap_proposed_intervals'], [[300, 387.0]])
        self.assertEqual(shadow['summary']['snap_would_move'], 1)
        end = next(q for q in shadow['boundary_queue'] if q['kind'] == 'end')
        self.assertEqual(end['snap_proposal']['status'], 'would_move')
        self.assertEqual(end['snap_proposal']['move_seconds'], -3.0)

    def test_extract_window_seek_is_relative_not_start_time(self):
        calls = []

        class R:
            returncode = 0
            stderr = ('[silencedetect] silence_start: 8.203\n'
                      '[silencedetect] silence_end: 9.322 | '
                      'silence_duration: 1.119\n')

        def runner(cmd, **kw):
            calls.append(cmd)
            if any('metadata=print' in a for a in cmd):
                path = [a for a in cmd if 'metadata=print' in a][0] \
                    .split('file=')[1]
                with open(path, 'w') as f:
                    f.write('frame:0 pts:1 pts_time:8.24\n'
                            'lavfi.scene_score=0.912\n')
            return R()

        feat = extract_window_features('x.ts', 900, 1807,
                                       start_time=7889.898, runner=runner)
        # -ss must be the relative window start (892), never +start_time.
        self.assertEqual(calls[0][calls[0].index('-ss') + 1], '892.000')
        self.assertEqual(feat['silences'], [[900.203, 901.322]])
        self.assertEqual(feat['scenes'], [[900.24, 0.912]])

    def test_cmcut_shadow_record_carries_boundary_queue(self):
        import cmcut_shadow
        analysis = {'duration': 1800, 'cm_intervals': [[300, 390]],
                    'candidate_intervals': [[300, 390]],
                    'program_intervals': [[0, 300], [390, 1800]],
                    'buckets': buckets(), 'review': []}
        feats = {'silence': [[386.5, 387.5]], 'scenes': [[387.0, 0.8]]}
        rec = cmcut_shadow.build_record('x.ts', analysis, feats, [])
        self.assertEqual(rec['cm_intervals'], [[300, 390]])
        self.assertEqual(len(rec['boundary_queue']), 2)
        end = next(q for q in rec['boundary_queue'] if q['kind'] == 'end')
        self.assertEqual(end['snap_proposal']['status'], 'would_move')
        self.assertIn('tokubo', rec['teacher_policy']['keep'])
        self.assertIn('teikyo', rec['teacher_policy']['cut'])

    def test_disabled_and_sidecar_path(self):
        shadow = build_shadow(1800, buckets(), [[300, 390]], [[300, 390]],
                              [], [[0, 300], [390, 1800]], enabled=False)
        self.assertIn('snap_disabled', shadow)
        self.assertEqual(sidecar_path('/x/a.mp4.cm.json'),
                         '/x/a.mp4.cm.shadow.json')
        self.assertEqual(sidecar_path('/x/a.json'), '/x/a.json.shadow.json')


if __name__ == '__main__':
    unittest.main()
