#!/usr/bin/env python3
"""CM interval analysis: logo coef + subtitle packet rate.
Usage: cm_analyze.py <ts> <median.png> <x> <y> <w> <h> <out.json>

Policy (2026-12-24): tokubo (special announcements, incl. own-work Blu-ray
announcements) are kept; sponsor credits (teikyo) are cut like CM; OP/ED/
programme kept; CM/promos cut. Shadow records (confidence, shrink-only
snap proposals, teacher-AI boundary queue) are added by cm_shadow.py and
never change the cut result; see docs/cmcut-shadow-2026-12-24.md."""
import json, os, statistics, subprocess, sys

STEP = 10
LOGO_LIMIT = 0.15
SUB_LIMIT = 15
SINGLE_LOGO = 0.30
SINGLE_SUB = 4
MIN_SECONDS = 20
CORE_LOGO = 0.03
SPARSE_MAX = 10
IDLE_SUB = 2
GAP_SECONDS = 20
GAP_LOGO = 0.40
GAP_SUB = 12
LOW_GAP_SECONDS = 40
LOW_GAP_SUB = 17
SPARSE_MIN = 40


def detect(buckets, duration, *, logo=LOGO_LIMIT, sub=SUB_LIMIT,
           core=CORE_LOGO, sparse=True, gap=GAP_SECONDS, gap_logo=GAP_LOGO,
           minimum=MIN_SECONDS):
    """Return intervals and update cm flags in place. Input buckets are contiguous."""
    peak = max((b['sub'] for b in buckets), default=0)
    flags = [b['logo'] < logo and b['sub'] < sub for b in buckets]
    for i in range(1, len(flags)-1):
        b = buckets[i]
        if flags[i-1] and flags[i+1] and b['logo'] < SINGLE_LOGO and b['sub'] < SINGLE_SUB:
            flags[i] = True

    intervals = []
    start = None
    for i, active in enumerate(flags + [False]):
        if active and start is None:
            start = i
        if active or start is None:
            continue
        run = buckets[start:i]
        start = None
        s = run[0]['t']
        end = min(run[-1]['t'] + STEP, duration)
        if end - s < minimum:
            continue
        # A real break should include at least one near-absent logo.
        if core is not None and all(b['logo'] >= core for b in run):
            continue
        if sparse and peak <= SPARSE_MAX:
            if (peak == 0 or s == 0) and end - s < SPARSE_MIN:
                continue
            if all(b['sub'] == IDLE_SUB for b in run):
                continue
        # Only join independently accepted breaks.
        if gap and intervals and 0 < s - intervals[-1][1] <= max(gap, LOW_GAP_SECONDS):
            between = buckets[int(intervals[-1][1] // STEP):s // STEP]
            short = len(between) * STEP <= gap and all(
                b["logo"] < gap_logo and b["sub"] < GAP_SUB for b in between)
            faint = len(between) * STEP <= LOW_GAP_SECONDS and all(
                b["logo"] < logo and b["sub"] < LOW_GAP_SUB for b in between)
            if short or faint:
                s = intervals.pop()[0]
        intervals.append([s, round(end, 1)])

    for b in buckets:
        b['cm'] = False
    for s, e in intervals:
        for b in buckets[s // STEP:]:
            if b['t'] >= e:
                break
            b['cm'] = True
    return intervals


def protect(buckets, duration, candidates, *, tail_limit=300, mid_limit=180,
            faint=0.05, sustained=3, card_limit=75, strong=0.5, pad=6,
            negative=-0.5, active=12):
    """Only remove or shorten cuts. Keep pre-filter sanity failures visible."""
    cuts, review = [], []
    if len(candidates) > 7 or sum(e-s for s, e in candidates) > duration * .40:
        for b in buckets:
            b["cm"] = False
        return [], [{'reason': 'unsafe_candidates'}]
    for s, e in candidates:
        tail = duration - e < 1
        i = s // STEP
        run = [b for b in buckets[i:] if b['t'] < e]
        reason = None
        keep = e
        if e-s > (tail_limit if tail else mid_limit):
            reason = 'long_tail' if tail else 'long_break'
            # Resume only after a weak but persistent watermark, followed
            # by two near-zero readings. Keep the first as transition margin.
            weak = 0
            seen = False
            for a, b in zip(run, run[1:]):
                weak = weak + 1 if a['logo'] >= CORE_LOGO else 0
                seen |= weak >= sustained
                if seen and max(abs(a['logo']), abs(b['logo'])) < CORE_LOGO:
                    keep = b['t']
                    break
        elif (all(b['sub'] == IDLE_SUB for b in run)
              and sum(b['logo'] <= negative for b in run) >= 2):
            reason = 'idle_negative_logo'
        elif tail and len(run) >= sustained and all(
                b['logo'] >= faint for b in run[:sustained]):
            reason = 'faint_tail'
            keep = s + sustained * STEP
        elif any(all(b['sub'] >= active and b['logo'] >= CORE_LOGO for b in run[j:j+sustained])
                 for j in range(len(run)-sustained+1)):
            reason = 'subtitle_and_logo'
        elif tail and e-s <= card_limit and i and buckets[i-1]['logo'] >= strong:
            reason = 'possible_card'
            keep = s + pad
        if reason:
            if e-keep < MIN_SECONDS:
                keep = e
            review.append({'reason': reason, 'protected': [s, keep]})
            s = keep
        if s < e:
            cuts.append([s, e])
    for b in buckets:
        b['cm'] = any(s <= b['t'] < e for s, e in cuts)
    return cuts, review


def main():
    import numpy as np
    from PIL import Image, ImageFilter
    ts, median_path = sys.argv[1], sys.argv[2]
    x, y, w, h = map(int, sys.argv[3:7]); out = sys.argv[7]
    W, H = 960, 540
    def run(cmd): return subprocess.run(cmd, capture_output=True, text=True, errors='replace', timeout=3600)

    probe = json.loads(run(['ffprobe','-v','error','-show_format','-show_streams','-of','json',ts]).stdout)
    duration = float(probe['format']['duration']); start_time = float(probe['format'].get('start_time',0))
    has_sub = any(s.get('codec_type')=='subtitle' for s in probe['streams'])

    median = np.asarray(Image.open(median_path).convert('L').resize((W,H)), dtype=np.float32)
    blur = np.asarray(Image.fromarray(median.astype(np.uint8)).filter(ImageFilter.BoxBlur(8)), dtype=np.float32)
    template = (median-blur)[y:y+h, x:x+w].copy(); template -= template.mean()
    tnorm2 = float((template*template).sum())
    if tnorm2 <= 0: sys.exit('logo template has zero variance')

    proc = subprocess.Popen(['ffmpeg','-v','error','-nostdin','-i',ts,'-vf',f'fps=1,scale={W}:{H},format=gray','-f','rawvideo','-'], stdout=subprocess.PIPE)
    coefs = []
    while True:
        buf = proc.stdout.read(W*H)
        if len(buf) < W*H: break
        frame = np.frombuffer(buf, dtype=np.uint8).reshape(H,W).astype(np.float32)
        crop = frame[y:y+h, x:x+w]; crop = crop - crop.mean()
        coefs.append(float((crop*template).sum()/tnorm2) if tnorm2>0 else 0.0)
    rc = proc.wait()
    if rc != 0: sys.exit(f'logo analysis ffmpeg failed rc={rc}')
    if abs(len(coefs) - duration) > 10: sys.exit(f'frame count mismatch coefs={len(coefs)} duration={duration}')
    smooth = [float(np.median(coefs[max(0,i-2):i+3])) for i in range(len(coefs))]

    sub_pts = []
    if has_sub:
        r = run(['ffprobe','-v','error','-select_streams','s:0','-show_entries','packet=pts_time','-of','csv=p=0',ts])
        if r.returncode != 0: sys.exit(f'subtitle ffprobe failed rc={r.returncode}')
        for line in r.stdout.splitlines():
            try: sub_pts.append(float(line.strip().rstrip(','))-start_time)
            except ValueError: pass

    sub_hist = {}
    for p in sub_pts:
        k = int(p // STEP) * STEP
        sub_hist[k] = sub_hist.get(k, 0) + 1
    buckets = []
    t = 0
    while t < duration:
        seg = smooth[t:t+STEP]
        if not seg: break
        logo = statistics.median(seg)
        sub = sub_hist.get(t, 0)
        buckets.append({'t':t,'logo':logo,'sub':sub})
        t += STEP
    candidates = detect(buckets, duration)
    intervals, review = protect(buckets, duration, candidates)
    for b in buckets:
        b['logo'] = round(b['logo'], 3)
    program=[]; prev=0
    for s,e in intervals:
        if s>prev: program.append([prev,s])
        prev=e
    if prev<duration and duration-prev>=1: program.append([prev,round(duration,1)])
    # Shadow records only (confidence / shrink-only snap proposals / teacher
    # boundary queue). Non-fatal by design: any failure is recorded in the
    # shadow block and the cut result above is used unchanged.
    shadow = None
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import cm_shadow
        enabled = os.environ.get('CMCUT_SHADOW', '1') != '0'
        provider = (lambda t: cm_shadow.extract_window_features(
            ts, t, duration, start_time=start_time)) if enabled else None
        shadow = cm_shadow.build_shadow(
            duration, buckets, candidates, intervals, review, program,
            feature_provider=provider,
            source_name=os.path.basename(ts), enabled=enabled)
        cm_shadow.write_sidecar(out, shadow)
    except Exception as exc:
        shadow = {'version': 1, 'mode': 'shadow_only_not_applied',
                  'errors': [f'{type(exc).__name__}: {exc}']}
    json.dump({'duration':duration,'candidate_intervals':candidates,'review':review,'cm_intervals':intervals,'program_intervals':program,'buckets':buckets,'shadow':shadow},open(out,'w'),ensure_ascii=False)
    print(json.dumps({'cm_intervals':intervals,'program_intervals':program}))


if __name__ == '__main__':
    main()
