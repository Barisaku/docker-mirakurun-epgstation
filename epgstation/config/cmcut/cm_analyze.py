#!/usr/bin/env python3
"""CM interval analysis: logo coef + subtitle packet rate.
Usage: cm_analyze.py <ts> <median.png> <x> <y> <w> <h> <out.json>"""
import json, re, statistics, subprocess, sys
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
    k = int(p // 10) * 10
    sub_hist[k] = sub_hist.get(k, 0) + 1
buckets = []
t = 0
while t < duration:
    seg = smooth[t:t+10]
    if not seg: break
    logo = statistics.median(seg)
    sub = sub_hist.get(t, 0)
    buckets.append({'t':t,'logo':round(logo,3),'sub':sub,'cm': logo<0.15 and sub<15})
    t += 10
for i in range(1,len(buckets)-1):
    # bridge only weak-evidence buckets: strong logo or subtitles protect program
    if not buckets[i]['cm'] and buckets[i-1]['cm'] and buckets[i+1]['cm'] and buckets[i]['logo'] < 0.30 and buckets[i]['sub'] < 4: buckets[i]['cm']=True
intervals=[]; start=None
for b in buckets:
    if b['cm'] and start is None: start=b['t']
    if not b['cm'] and start is not None:
        if b['t']-start>=20: intervals.append([start,b['t']])
        start=None
if start is not None:
    end = min(buckets[-1]['t']+10, duration)
    if end-start>=20: intervals.append([start,round(end,1)])
program=[]; prev=0
for s,e in intervals:
    if s>prev: program.append([prev,s])
    prev=e
if prev<duration and duration-prev>=1: program.append([prev,round(duration,1)])
json.dump({'duration':duration,'cm_intervals':intervals,'program_intervals':program,'buckets':buckets},open(out,'w'),ensure_ascii=False)
print(json.dumps({'cm_intervals':intervals,'program_intervals':program}))
