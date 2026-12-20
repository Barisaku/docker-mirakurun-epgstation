#!/usr/bin/env python3
"""CM interval analysis: logo coef + subtitle packet rate.
Usage: cm_analyze.py <ts> <median.png> <x> <y> <w> <h> <out.json>"""
import json, statistics, subprocess, sys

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
    intervals = detect(buckets, duration)
    for b in buckets:
        b['logo'] = round(b['logo'], 3)
    program=[]; prev=0
    for s,e in intervals:
        if s>prev: program.append([prev,s])
        prev=e
    if prev<duration and duration-prev>=1: program.append([prev,round(duration,1)])
    json.dump({'duration':duration,'cm_intervals':intervals,'program_intervals':program,'buckets':buckets},open(out,'w'),ensure_ascii=False)
    print(json.dumps({'cm_intervals':intervals,'program_intervals':program}))


if __name__ == '__main__':
    main()
