#!/usr/bin/env python3
"""Shadow-mode records for CM-cut analysis (record only, never applied).

Policy (user decision 2026-12-24): tokubo / special announcements, including
own-work Blu-ray announcements, are KEPT. Sponsor credits (teikyo) are cut
like CM. OP/ED/programme are kept; CM and programme promos (bansen) are cut.
This module only records that policy plus, per recording:
  * a confidence score for each CM candidate / final cut interval,
  * shrink-only snap proposals (silence + scene-change candidates near each
    interior boundary, with the would-be move; NOT applied to the cut),
  * a boundary queue that a later teacher-AI pass can consume to extract
    contact sheets (paper-strip frames) and judge keep/cut on each side.
Nothing here changes detect()/protect() results or the encode profile.
All failures are non-fatal: build_shadow() records errors instead of raising,
so the encode main line is never taken down by shadow recording.
Production wiring: cmcut_shadow.py (detached, after encode) imports
build_shadow() from here to attach the boundary queue and detailed policy
to its sidecar record, reusing its full-file silence/scene features.
cm_analyze.py itself is unchanged. extract_window_features() is a tested
windowed alternative kept for offline use.
"""
import json
import os
import re
import subprocess
import tempfile
import time

SHADOW_VERSION = 1

# 方針 (2026-12-24 ユーザー決定): 特報は残す。提供はCM扱いで切る。
POLICY = {
    'decided': '2026-12-24',
    'keep': ['programme', 'OP', 'ED', 'tokubo'],
    'cut': ['CM', 'teikyo', 'bansen'],
    'notes_ja': ('特報（自作品Blu-ray告知含む）=keep、提供=CM扱いでcut、'
                 'OP/ED/本編=keep、CM/番宣=cut'),
    'teacher_prompt_ja': (
        '境界の前後を分類してください。特報（自作品のBlu-ray告知を含む）は'
        'keep、提供クレジットはCM扱いでcut、OP/ED/本編はkeep、'
        'CM/番宣はcut。OP/本編映像にスポンサーロゴが重なったら提供=cut。'),
}

# Final shrink-only parameters from the 2026-12-24 snap experiment (案A S2).
SNAP_PARAMS = {
    'direction': 'shrink',   # proposals may only shrink a cut, never expand it
    'noise_db': -50,
    'scene_thr': 0.4,
    'snap_win': 4.0,
    'q_min': 0.35,
    'lam_dist': 0.04,
    'stay_tol': 1.5,
    'min_sil': 0.3,
    'sil_margin': 0.5,
    'min_len': 10.0,
}

WINDOW_HALF = 8.0        # feature extraction window around a boundary (s)
TOTAL_TIMEOUT = 240.0    # overall shadow extraction budget (s)
CALL_TIMEOUT = 60.0      # per ffmpeg call (s)


def _fit15(length, tol=1.5):
    if length < 5:
        return 0.0
    r = length % 15.0
    return max(0.0, 1.0 - min(r, 15.0 - r) / tol)


def interval_confidence(iv, buckets, duration, protected=False, snap_near=None):
    """0..1 confidence that iv is really a CM break (案A formula).

    snap_near: optional (hits, needed) count of interior boundaries with a
    snap candidate nearby; when given it contributes 15% of the score.
    Returns (score, terms) so the record stays explainable later.
    """
    s, e = iv
    bs = [b for b in buckets if s <= b['t'] < e] or \
         [b for b in buckets if b['t'] <= s][-1:] or [{'logo': 0.0, 'sub': 0}]
    logos = sorted(b['logo'] for b in bs)
    med, mx = logos[len(logos) // 2], logos[-1]
    sub_rate = sum(b['sub'] for b in bs) / len(bs)
    length = e - s
    terms = {
        'logo_median': 1.0 - min(max(med - 0.03, 0.0) / 0.12, 1.0),
        'logo_max': 1.0 - min(max(mx - 0.05, 0.0) / 0.35, 1.0),
        'subtitle': 1.0 - min(sub_rate / 8.0, 1.0),
        'length': min(max((length - 20.0) / 60.0, 0.0), 1.0),
        'fit15': _fit15(length),
        'position': 1.0 if duration - e < 1.0 else (0.7 if s < 1.0 else 0.6),
    }
    score = (0.30 * terms['logo_median'] + 0.15 * terms['logo_max']
             + 0.20 * terms['subtitle'] + 0.10 * terms['length']
             + 0.10 * terms['fit15'] + 0.15 * terms['position'])
    if snap_near is not None:
        hits, needed = snap_near
        terms['snap_near'] = (hits / needed) if needed else 0.5
        score = 0.85 * score + 0.15 * terms['snap_near']
    if protected:
        terms['protected_penalty'] = -0.20
        score -= 0.20
    return max(0.0, min(1.0, score)), {k: round(v, 3) for k, v in terms.items()}


def snap_candidates(silences, scenes, params=SNAP_PARAMS):
    """Scene points sitting in/next to a silence span -> [(t, quality)]."""
    sil = [(s, e) for s, e in silences
           if e is not None and e - s >= params['min_sil']]
    out = []
    for t, scene_score in scenes:
        if scene_score < params['scene_thr']:
            continue
        best = None
        for s, e in sil:
            if s - params['sil_margin'] > t:
                break
            if e + params['sil_margin'] < t:
                continue
            d = 0.0 if s <= t <= e else min(abs(t - s), abs(t - e))
            q = (0.4 * min((e - s) / 1.0, 1.0)
                 + 0.4 * min(scene_score / 0.8, 1.0)
                 + 0.2 * (1.0 - d / params['sil_margin']))
            if best is None or q > best:
                best = q
        if best is not None:
            out.append((round(t, 3), round(best, 3)))
    return out


def propose_snap(intervals, duration, cands_by_boundary, params=SNAP_PARAMS):
    """Shrink-only snap proposals for final intervals. Never applied.

    cands_by_boundary: {(interval_index, 'start'|'end'): [(t, quality), ...]}
    Returns (proposed_intervals, per-boundary proposal dicts). Sequential
    application on a copy mirrors the experiment, so neighbouring moves and
    the minimum-length guard interact the same way they would if applied.
    """
    iv = [list(x) for x in intervals]
    proposals = {}
    for i in range(len(iv)):
        for kind in ('start', 'end'):
            k = 0 if kind == 'start' else 1
            b = iv[i][k]
            key = (i, kind)
            if (kind == 'start' and b < 1.0) or \
               (kind == 'end' and duration - b < 1.0):
                proposals[key] = {'boundary': b, 'kind': kind,
                                  'status': 'edge_not_movable'}
                continue
            cands = cands_by_boundary.get(key)
            if cands is None:
                proposals[key] = {'boundary': b, 'kind': kind,
                                  'status': 'features_unavailable'}
                continue
            near = sorted(
                ({'t': t, 'quality': q, 'move': round(t - b, 3),
                  'direction': ('shrink' if (t > b) == (kind == 'start')
                                else 'expand')}
                 for t, q in cands
                 if abs(t - b) <= params['snap_win'] and abs(t - b) >= 0.05),
                key=lambda c: -c['quality'])
            entry = {'boundary': b, 'kind': kind, 'candidates': near[:3]}
            if any(abs(t - b) <= params['stay_tol'] and q >= params['q_min']
                   for t, q in cands):
                entry['status'] = 'stay_within_tolerance'
                proposals[key] = entry
                continue
            lo = (iv[i - 1][1] if i > 0 else 0.0) if kind == 'start' \
                else iv[i][0] + params['min_len']
            hi = iv[i][1] - params['min_len'] if kind == 'start' \
                else (iv[i + 1][0] if i + 1 < len(iv) else duration)
            best = None
            for c in near:
                if c['quality'] < params['q_min'] or c['direction'] != 'shrink':
                    continue
                if not (lo <= c['t'] <= hi):
                    continue
                score = c['quality'] - params['lam_dist'] * abs(c['move'])
                if best is None or score > best[0]:
                    best = (score, c)
            if best is not None and best[0] > 0:
                c = best[1]
                entry.update(status='would_move', proposed_t=c['t'],
                             move_seconds=c['move'], quality=c['quality'],
                             score=round(best[0], 3))
                iv[i][k] = round(c['t'], 2)
            elif near and all(c['direction'] == 'expand' or
                              c['quality'] < params['q_min'] for c in near):
                entry['status'] = 'no_shrink_candidate'
            elif near:
                entry['status'] = 'candidate_blocked_by_guard'
            else:
                entry['status'] = 'no_candidate'
            proposals[key] = entry
    return iv, proposals


def _parse_silences(stderr, offset):
    out, start = [], None
    for line in stderr.splitlines():
        m = re.search(r'silence_start: (-?[\d.]+)', line)
        if m:
            start = max(0.0, float(m.group(1)))
        m = re.search(r'silence_end: ([\d.]+) \| silence_duration: ([\d.]+)', line)
        if m and start is not None:
            out.append([round(start + offset, 3),
                        round(float(m.group(1)) + offset, 3)])
            start = None
    if start is not None:
        out.append([round(start + offset, 3), None])
    return out


def _parse_scenes(text, offset):
    out, t = [], None
    for line in text.splitlines():
        m = re.search(r'pts_time:(-?[\d.]+)', line)
        if m:
            t = float(m.group(1))
        m = re.search(r'lavfi\.scene_score=([\d.]+)', line)
        if m and t is not None:
            out.append([round(t + offset, 3), round(float(m.group(1)), 3)])
            t = None
    return out


def extract_window_features(ts, center, duration, *, start_time=0.0,
                            runner=subprocess.run, timeout=CALL_TIMEOUT):
    """Silence (-50 dB) + scene points in center +/- WINDOW_HALF seconds.

    Times are returned on the same relative timeline as cm_analyze buckets
    (0 = recording start). Raises on ffmpeg failure; caller treats it as
    non-fatal. Input seeking keeps this to a few seconds per boundary
    instead of a full-file rescan.
    """
    win_start = max(0.0, center - WINDOW_HALF)
    win_len = min(duration, center + WINDOW_HALF) - win_start
    # ffmpeg input seeking is already relative to the container start_time
    # (verified on a TS with start_time=7889.9: -ss 892 lands at relative
    # 892 s; adding start_time seeks past EOF). start_time is accepted for
    # call-site clarity and deliberately not added.
    seek = win_start
    base = ['ffmpeg', '-nostdin', '-v', 'info', '-threads', '2',
            '-ss', f'{seek:.3f}', '-t', f'{win_len:.3f}', '-i', ts]
    r = runner(base + ['-vn', '-af',
                       f"silencedetect=noise={SNAP_PARAMS['noise_db']}dB:d=0.2",
                       '-f', 'null', '-'],
               capture_output=True, text=True, errors='replace',
               timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f'silencedetect failed rc={r.returncode}')
    silences = _parse_silences(r.stderr, win_start)

    fd, meta_path = tempfile.mkstemp(prefix='cmcut-scene-', suffix='.txt')
    os.close(fd)
    try:
        vf = ("scale=224:126:flags=fast_bilinear,select='gt(scene,0.2)',"
              f'metadata=print:file={meta_path}')
        r = runner(base + ['-an', '-sn', '-vf', vf, '-f', 'null', '-'],
                   capture_output=True, text=True, errors='replace',
                   timeout=timeout)
        if r.returncode != 0:
            raise RuntimeError(f'scene detect failed rc={r.returncode}')
        with open(meta_path) as f:
            scenes = _parse_scenes(f.read(), win_start)
    finally:
        try:
            os.unlink(meta_path)
        except OSError:
            pass
    # Drop anything the seek could not place inside the window.
    lo, hi = win_start - 1.0, win_start + win_len + 1.0
    silences = [s for s in silences if lo <= s[0] <= hi]
    scenes = [s for s in scenes if lo <= s[0] <= hi]
    return {'silences': silences, 'scenes': scenes,
            'window': [round(win_start, 3), round(win_start + win_len, 3)]}


def _mapped_mp4_time(t, program_intervals):
    """Where relative time t lands in the CM-cut MP4 timeline, if kept."""
    acc = 0.0
    for s, e in program_intervals:
        if s <= t <= e:
            return round(acc + (t - s), 3)
        acc += e - s
    return None


def build_shadow(duration, buckets, candidates, intervals, review,
                 program_intervals, *, feature_provider=None,
                 source_name=None, enabled=True):
    """Assemble the shadow record. Never raises; errors are recorded."""
    shadow = {
        'version': SHADOW_VERSION,
        'mode': 'shadow_only_not_applied',
        'policy': POLICY,
        'snap_params': SNAP_PARAMS,
        'source_name': source_name,
        'errors': [],
    }
    try:
        _build(shadow, duration, buckets, candidates, intervals, review,
               program_intervals, feature_provider, enabled)
    except Exception as exc:  # shadow must never break the encode
        shadow['errors'].append(f'{type(exc).__name__}: {exc}')
    return shadow


def _build(shadow, duration, buckets, candidates, intervals, review,
           program_intervals, feature_provider, enabled):
    protected_spans = [r['protected'] for r in review if r.get('protected')]

    def is_protected(iv):
        return any(abs(p[1] - iv[0]) < 1.0 or abs(p[0] - iv[1]) < 1.0
                   for p in protected_spans)

    # --- feature extraction per interior final boundary (bounded, non-fatal)
    cands_by_boundary = {}
    feature_errors = {}
    deadline = time.monotonic() + TOTAL_TIMEOUT
    if enabled and feature_provider is not None:
        for i, (s, e) in enumerate(intervals):
            for kind, t in (('start', s), ('end', e)):
                if (kind == 'start' and t < 1.0) or \
                   (kind == 'end' and duration - t < 1.0):
                    continue
                if time.monotonic() > deadline:
                    feature_errors[f'{i}:{kind}'] = 'shadow_timeout_budget'
                    continue
                try:
                    feat = feature_provider(t)
                    cands_by_boundary[(i, kind)] = snap_candidates(
                        feat['silences'], feat['scenes'])
                except Exception as exc:
                    feature_errors[f'{i}:{kind}'] = \
                        f'{type(exc).__name__}: {exc}'
    elif not enabled:
        shadow['snap_disabled'] = 'CMCUT_SHADOW=0'
    if feature_errors:
        shadow['errors'].append({'feature_extraction': feature_errors})

    proposed, proposals = propose_snap(intervals, duration, cands_by_boundary)
    shadow['snap_proposed_intervals'] = proposed
    shadow['snap_applied'] = False

    # --- confidence per candidate and per final interval
    def snap_near_for(i, iv):
        if not cands_by_boundary:
            return None
        hits = needed = 0
        for kind, t in (('start', iv[0]), ('end', iv[1])):
            if (kind == 'start' and t < 1.0) or \
               (kind == 'end' and duration - t < 1.0):
                continue
            needed += 1
            if any(abs(ct - t) <= 6.0 and q >= SNAP_PARAMS['q_min']
                   for ct, q in cands_by_boundary.get((i, kind), [])):
                hits += 1
        return hits, needed

    shadow['candidate_confidence'] = [
        {'interval': list(iv),
         'confidence': round(interval_confidence(
             iv, buckets, duration, is_protected(iv))[0], 3)}
        for iv in candidates]
    final_conf = []
    for i, iv in enumerate(intervals):
        score, terms = interval_confidence(
            iv, buckets, duration, is_protected(iv), snap_near_for(i, iv))
        final_conf.append({'interval': list(iv), 'confidence': round(score, 3),
                           'terms': terms, 'protected': is_protected(iv)})
    shadow['interval_confidence'] = final_conf

    # --- boundary queue for a later teacher-AI pass
    queue = []

    def add_boundary(t, kind, source, interval_index, applied,
                     confidence=None, proposal=None, reason=None):
        if t < 1.0 or duration - t < 1.0:
            return
        if any(q['t'] == t and q['kind'] == kind and q['source'] == source
               for q in queue):
            return
        before = 'keep' if kind == 'start' else 'cut'
        queue.append({
            'id': f'B{len(queue) + 1:03d}',
            't': t,
            'kind': kind,               # start: keep->cut, end: cut->keep
            'source': source,           # final | candidate | protected
            'interval_index': interval_index,
            'applied': applied,         # part of the actual cut or not
            'current_before': before,
            'current_after': 'cut' if before == 'keep' else 'keep',
            'interval_confidence': confidence,
            'snap_proposal': proposal,
            'protect_reason': reason,
            'mp4_t': _mapped_mp4_time(t, program_intervals),
            'strip': {'window_seconds': [-30, 30], 'frame_interval': 5,
                      'frames': 13,
                      'extract_from': 'original_ts_preferred_else_mp4_t'},
            'teacher': {'status': 'pending', 'before': None, 'after': None,
                        'transition_offset': None, 'confidence': None,
                        'reason': None},
        })

    for i, iv in enumerate(intervals):
        for kind, t in (('start', iv[0]), ('end', iv[1])):
            add_boundary(t, kind, 'final', i, True,
                         final_conf[i]['confidence'],
                         proposals.get((i, kind)))
    final_set = {(iv[0], 'start') for iv in intervals} | \
                {(iv[1], 'end') for iv in intervals}
    for i, iv in enumerate(candidates):
        for kind, t in (('start', iv[0]), ('end', iv[1])):
            if (t, kind) not in final_set:
                add_boundary(t, kind, 'candidate', i, False,
                             shadow['candidate_confidence'][i]['confidence'])
    for r in review:
        span = r.get('protected')
        if span:
            add_boundary(span[0], 'start', 'protected', None, False,
                         reason=r.get('reason'))
            add_boundary(span[1], 'end', 'protected', None, False,
                         reason=r.get('reason'))
    queue.sort(key=lambda q: (q['t'], q['kind'], q['source']))
    for n, q in enumerate(queue, 1):
        q['id'] = f'B{n:03d}'
    shadow['boundary_queue'] = queue
    shadow['summary'] = {
        'candidates': len(candidates),
        'final_intervals': len(intervals),
        'boundaries_queued': len(queue),
        'snap_would_move': sum(1 for p in proposals.values()
                               if p.get('status') == 'would_move'),
        'snap_move_seconds_total': round(sum(
            abs(p['move_seconds']) for p in proposals.values()
            if p.get('status') == 'would_move'), 3),
    }


def sidecar_path(out_path):
    if out_path.endswith('.cm.json'):
        return out_path[:-len('.cm.json')] + '.cm.shadow.json'
    return out_path + '.shadow.json'


def write_sidecar(out_path, shadow):
    """Best-effort sidecar next to the analysis JSON. Returns path or None."""
    path = sidecar_path(out_path)
    try:
        with open(path, 'w') as f:
            json.dump(shadow, f, ensure_ascii=False)
        return path
    except Exception:
        return None
