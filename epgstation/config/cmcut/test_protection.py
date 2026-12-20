"""Run with python3 -m unittest discover -s epgstation/config/cmcut."""
import unittest

from cm_analyze import detect, protect


def sample(values, sub=2, start=0):
    return [dict(t=start+10*i, logo=v, sub=sub) for i, v in enumerate(values)]


class ProtectionTest(unittest.TestCase):
    def test_long_tail_transition(self):
        buckets = sample([1]*80 + [.06]*10 + [0]*22, 6)
        raw = detect(buckets, 1120)
        self.assertEqual(raw, [[800, 1120]])
        cuts, review = protect(buckets, 1120, raw)
        self.assertEqual(cuts, [[910, 1120]])
        self.assertEqual(review[0]['protected'], [800, 910])

    def test_independent_breaks(self):
        buckets = sample([1]*10 + [.12, -.73, -.72] + [1]*4)
        buckets += sample([0]*4 + [1]*40, 6, 170)
        buckets[-1]["sub"] = 20
        cuts, review = protect(buckets, 610, detect(buckets, 610))
        self.assertEqual(cuts, [[170, 210]])
        self.assertEqual(review[0]['protected'], [100, 130])

    def test_subtitles_and_long_middle(self):
        for values in ([.06]*3 + [0]*3, [0]*19):
            buckets = sample([1]*30 + values + [1]*30, 12)
            duration = len(buckets)*10
            cuts, review = protect(buckets, duration, detect(buckets, duration))
            self.assertFalse(cuts)
            self.assertEqual(len(review), 1)

    def test_tail(self):
        for values, start in (([.09]*3 + [0]*3, 330), ([0]*6, 306)):
            buckets = sample([1]*30 + values, 6)
            cuts, review = protect(buckets, 360, detect(buckets, 360))
            self.assertEqual(cuts, [[start, 360]])
            self.assertFalse(buckets[30]['cm'])
            self.assertTrue(buckets[-1]['cm'])

    def test_sanity_before_protection(self):
        for raw in ([[0, 410]], [[100*i, 100*i+20] for i in range(8)]):
            buckets = sample([0]*100, 6)
            cuts, review = protect(buckets, 1000, raw)
            self.assertFalse(cuts)
            self.assertEqual(review, [{'reason': 'unsafe_candidates'}])
            self.assertFalse(any(b['cm'] for b in buckets))


if __name__ == '__main__':
    unittest.main()
