#!/usr/bin/env python3
"""Extract station logo candidate by median-stacking frames."""
import glob, os, subprocess, sys
import numpy as np
from PIL import Image

ts, outdir = sys.argv[1], sys.argv[2]
os.makedirs(outdir, exist_ok=True)
subprocess.run(['ffmpeg','-v','error','-nostdin','-i',ts,'-vf','fps=1/20,scale=960:540',
                '-frames:v','80', os.path.join(outdir,'f%03d.png')], check=True)
files = sorted(glob.glob(os.path.join(outdir,'f*.png')))
frames = np.stack([np.asarray(Image.open(f).convert('L'), dtype=np.float32) for f in files])
median = np.median(frames, axis=0)
std = frames.std(axis=0)
Image.fromarray(median.astype(np.uint8)).save(os.path.join(outdir,'median.png'))
Image.fromarray(np.clip(std*4,0,255).astype(np.uint8)).save(os.path.join(outdir,'std.png'))
h,w = median.shape
corners = {'top-left':(0,0),'top-right':(0,w-240),'bottom-left':(h-135,0),'bottom-right':(h-135,w-240)}
for name,(y,x) in corners.items():
    region_std = std[y:y+135, x:x+240]
    print(name, 'mean_std=%.1f'%region_std.mean(), 'low_std_pixels=%d'%int((region_std<5).sum()))
print('frames', len(files))
