#!/usr/bin/env python3
"""Logo presence timeline via template matching against median-stack logo.
Usage: logo_timeline.py <ts> <median.png> <out.json> [x y w h]
If bbox omitted, auto-detect logo bbox from median high-pass in corners."""
import json, subprocess, sys
import numpy as np
from PIL import Image, ImageFilter

ts, median_path, out = sys.argv[1], sys.argv[2], sys.argv[3]
W, H = 960, 540
median = np.asarray(Image.open(median_path).convert('L').resize((W, H)), dtype=np.float32)
blur = np.asarray(Image.fromarray(median.astype(np.uint8)).filter(ImageFilter.BoxBlur(8)), dtype=np.float32)
hp = median - blur

if len(sys.argv) >= 8:
    x, y, w, h = map(int, sys.argv[4:8])
else:
    # search corners for high-pass energy clusters
    mask = np.abs(hp) > 12
    best = None
    corners = [(0,0,W//2,H//4),(W//2,0,W,H//4),(0,3*H//4,W//2,H),(W//2,3*H//4,W,H)]
    for (x0,y0,x1,y1) in corners:
        sub = mask[y0:y1, x0:x1]
        # column/row density to find tight bbox of dense region
        col = sub.sum(axis=0); row = sub.sum(axis=1)
        cols = np.where(col > 3)[0]; rows = np.where(row > 3)[0]
        if len(cols) == 0 or len(rows) == 0: continue
        score = sub.sum()
        if best is None or score > best[0]:
            best = (score, x0+cols.min(), y0+rows.min(), x0+cols.max(), y0+rows.max())
    _, x, y, x1, y1 = best
    # pad
    x = max(0, x-4); y = max(0, y-4); x1 = min(W, x1+4); y1 = min(H, y1+4)
    w, h = x1-x, y1-y
print(f"logo bbox x={x} y={y} w={w} h={h}")

template = hp[y:y+h, x:x+w].copy()
template -= template.mean()
tnorm = np.linalg.norm(template)
weight = np.abs(template)

proc = subprocess.Popen(['ffmpeg','-v','error','-nostdin','-i',ts,
                         '-vf',f'fps=1,scale={W}:{H},format=gray','-f','rawvideo','-'],
                        stdout=subprocess.PIPE)
scores = []
frame_size = W*H
t = 0
while True:
    buf = proc.stdout.read(frame_size)
    if len(buf) < frame_size: break
    frame = np.frombuffer(buf, dtype=np.uint8).reshape(H, W).astype(np.float32)
    crop = frame[y:y+h, x:x+w]
    # high-pass crop via subtracting local mean approximation (box blur via integral is costly; use mean+gradient)
    crop_hp = crop - crop.mean()
    denom = np.linalg.norm(crop_hp) * tnorm
    corr = float((crop_hp * template).sum() / denom) if denom > 0 else 0.0
    coef = float((crop_hp * template).sum() / (tnorm * tnorm)) if tnorm > 0 else 0.0
    # weighted brightness of logo pixels vs surroundings proxy
    scores.append({'t': t, 'corr': round(corr, 4), 'coef': round(coef, 4)})
    t += 1
proc.wait()

vals = np.array([s['coef'] for s in scores])
# smooth 5s median
smooth = np.array([np.median(vals[max(0,i-2):i+3]) for i in range(len(vals))])
for s, v in zip(scores, smooth): s['corr_smooth'] = round(float(v), 4)

# candidate CM: smooth corr below threshold (midpoint between percentiles)
lo, hi = np.percentile(smooth, 10), np.percentile(smooth, 90)
thr = float((lo + hi) / 2)
intervals = []
start = None
for i, v in enumerate(smooth):
    if v < thr and start is None: start = i
    if v >= thr and start is not None:
        if i - start >= 15: intervals.append([start, i])
        start = None
if start is not None and len(smooth) - start >= 15: intervals.append([start, len(smooth)])

result = {'file': ts, 'bbox': [int(x),int(y),int(w),int(h)], 'threshold': round(thr,4),
          'corr_p10': round(float(lo),4), 'corr_p50': round(float(np.percentile(smooth,50)),4),
          'corr_p90': round(float(hi),4), 'cm_candidate_intervals': intervals, 'scores': scores}
json.dump(result, open(out,'w'), ensure_ascii=False)
print(f"frames={len(scores)} p10={lo:.3f} p50={np.percentile(smooth,50):.3f} p90={hi:.3f} thr={thr:.3f}")
print("cm_candidates:", intervals)
