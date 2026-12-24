import json, os, subprocess, sys, tempfile, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cmcut_shadow as cs

SCRIPT = os.path.join(HERE, 'cmcut_shadow.py')
DUR = 600.0


def buckets(logo=0.0, sub=0.0):
    return [dict(t=t, logo=logo, sub=sub) for t in range(0, 600, 10)]


def feats(sc_times, sil_len=1.0):
    """a silence span around each scene time, scene score 0.8"""
    return dict(silence=[[t - 0.3, t - 0.3 + sil_len] for t in sc_times],
                scenes=[[t, 0.8] for t in sc_times])


def cands_of(f):
    return cs.candidates(f['silence'], f['scenes'])


def analysis(cm, **kw):
    d = dict(duration=DUR, cm_intervals=cm, buckets=buckets(), review=[])
    d.update(kw)
    return d


class T(unittest.TestCase):
    def test_shrink_only_never_expands(self):
        iv = [[100, 160]]
        out, moves = cs.snap_shrink(iv, DUR, cands_of(feats([97, 102.5, 157.5, 163])))
        self.assertGreaterEqual(out[0][0], 100)
        self.assertLessEqual(out[0][1], 160)
        self.assertTrue(moves)
        self.assertTrue(all(m['expand'] is False for m in moves))
        # only expanding candidates -> no moves at all
        out, moves = cs.snap_shrink(iv, DUR, cands_of(feats([97, 163])))
        self.assertEqual((out, moves), ([[100, 160]], []))

    def test_stay_tol(self):
        out, moves = cs.snap_shrink([[100, 160]], DUR, cands_of(feats([101.0, 103.5])))
        self.assertEqual(out[0][0], 100)  # 101 within 1.5 -> stay
        self.assertFalse([m for m in moves if m['kind'] == 'S'])
        out, _ = cs.snap_shrink([[100, 160]], DUR, cands_of(feats([103.5])))
        self.assertEqual(out[0][0], 103.5)

    def test_min_len_and_no_overlap(self):
        out, _ = cs.snap_shrink([[100, 112]], DUR, cands_of(feats([103.9, 108.5])))
        self.assertGreaterEqual(out[0][1] - out[0][0], 10.0)
        out, _ = cs.snap_shrink([[100, 160], [162, 230]], DUR, cands_of(feats([102, 158, 164, 228])))
        for a, b in zip(out, out[1:]):
            self.assertLessEqual(a[1], b[0])
        for a in out:
            self.assertGreaterEqual(a[1] - a[0], 10.0)

    def test_head_tail_boundaries_untouched(self):
        out, _ = cs.snap_shrink([[0, 60], [560, 600]], DUR, cands_of(feats([2, 58, 562, 598])))
        self.assertEqual(out[0][0], 0)
        self.assertEqual(out[1][1], 600)

    def test_conf_range_and_protected_penalty(self):
        c = cands_of(feats([100, 160]))
        a = cs.interval_conf([100, 160], buckets(), DUR, False, 1.5, c)
        b = cs.interval_conf([100, 160], buckets(), DUR, True, 1.5, c)
        self.assertTrue(0 <= b < a <= 1)
        self.assertAlmostEqual(a - b, 0.2, places=6)
        bad = cs.interval_conf([100, 160], buckets(logo=1.0, sub=50), DUR, True, 1.5, c)
        self.assertTrue(0 <= bad <= 1)

    def test_protected_flags(self):
        self.assertEqual(cs.protected_flags([[100, 160.5], [300, 360]], [dict(protected=[160, 170])]),
                         [True, False])
        self.assertEqual(cs.protected_flags([[100, 160]], [dict(protected=None), 'x']), [False])

    def test_fit15(self):
        self.assertEqual(cs.fit15(60), 1.0)
        self.assertEqual(cs.fit15(67.5), 0.0)
        self.assertEqual(cs.fit15(3), 0.0)

    def test_record_policy_and_prod_unchanged(self):
        cm = [[100, 160], [300, 375]]
        with tempfile.TemporaryDirectory() as d:
            ap, op = os.path.join(d, 'a.json'), os.path.join(d, 'o.shadow.json')
            json.dump(analysis(cm), open(ap, 'w'))
            cs.run('/x/y/rec.ts', ap, op, extractor=lambda m: feats([102, 158, 300, 375]))
            disk = json.load(open(op))
        self.assertEqual(disk['schema'], 'cmcut-shadow/1')
        self.assertEqual(disk['media'], 'rec.ts')
        self.assertEqual(disk['cm_intervals'], cm)
        self.assertEqual([[i['s'], i['e']] for i in disk['intervals']], cm)
        p = disk['policy']
        self.assertEqual((p['tokuhou'], p['teikyou'], p['op_ed']), ('keep', 'cut', 'keep'))
        self.assertIn('特報=残す', p['note'])
        self.assertIn('提供=CM扱い', p['note'])
        self.assertEqual(disk['params']['direction'], 'shrink')
        self.assertEqual(disk['errors'], [])
        self.assertTrue(disk['created_at'].endswith('+09:00'))
        for k in ('duration', 'feature_counts', 'elapsed_s', 'snap_proposal'):
            self.assertIn(k, disk)
        self.assertTrue(all(0 <= i['conf'] <= 1 for i in disk['intervals']))

    def test_failure_feature_extraction(self):
        def boom(m):
            raise RuntimeError('ffmpeg missing')
        with tempfile.TemporaryDirectory() as d:
            ap, op = os.path.join(d, 'a.json'), os.path.join(d, 'o.json')
            json.dump(analysis([[100, 160]]), open(ap, 'w'))
            cs.run('m.ts', ap, op, extractor=boom)
            disk = json.load(open(op))
        self.assertTrue(disk['errors'])
        self.assertEqual(disk['cm_intervals'], [[100, 160]])
        self.assertIsNone(disk['intervals'][0]['conf'])
        self.assertEqual(disk['policy']['tokuhou'], 'keep')

    def test_cli_bad_inputs_exit0(self):
        with tempfile.TemporaryDirectory() as d:
            ap, op = os.path.join(d, 'a.json'), os.path.join(d, 'o.json')
            json.dump(analysis([[100, 160]]), open(ap, 'w'))
            r = subprocess.run([sys.executable, '-I', SCRIPT, '/nonexistent/x.ts', ap, op])
            self.assertEqual(r.returncode, 0)
            self.assertTrue(json.load(open(op))['errors'])
            open(ap, 'w').write('{not json')
            op2 = os.path.join(d, 'o2.json')
            r = subprocess.run([sys.executable, '-I', SCRIPT, '/nonexistent/x.ts', ap, op2])
            self.assertEqual(r.returncode, 0)
            d2 = json.load(open(op2))
            self.assertTrue(d2['errors'])
            self.assertEqual(d2['policy']['teikyou'], 'cut')
            self.assertFalse([f for f in os.listdir(d) if '.tmp.' in f])  # atomic: no leftovers

    def test_cli_argv_misuse_nonzero(self):
        self.assertNotEqual(subprocess.run([sys.executable, '-I', SCRIPT], capture_output=True).returncode, 0)

    def test_degenerate_buckets_isolated(self):
        with tempfile.TemporaryDirectory() as d:
            ap, op = os.path.join(d, 'a.json'), os.path.join(d, 'o.json')
            json.dump(analysis([[100, 160]], buckets=[]), open(ap, 'w'))
            cs.run('m.ts', ap, op, extractor=lambda m: feats([100]))
            disk = json.load(open(op))
        self.assertTrue(any('conf' in e for e in disk['errors']))
        self.assertEqual(disk['cm_intervals'], [[100, 160]])


if __name__ == '__main__':
    unittest.main()
