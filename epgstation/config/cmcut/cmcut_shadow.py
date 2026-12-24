#!/usr/bin/env python3
"""CM-cut shadow recorder (RECORD ONLY: never alters production intervals).

usage: cmcut_shadow.py <media> <analysis.json> <out.shadow.json>

Reads the production analysis JSON (cm_analyze.py output), extracts silence/scene
features with ffmpeg, and records per-interval confidence, a shrink-only snap
proposal and the 15 s fit, so labels can be accumulated and re-judged later.

方針 (user decision 2026-12-24):
  特報 (予告/告知カード。自社Blu-ray告知含む) = 残す(CMとして切らない)
  提供 (スポンサークレジット)                 = CM扱いで切る
  OP/ED                                       = 残す
シャドウ自体は特報を判定しない。方針文字列(POLICY)をレコードに残し、将来のラベル付けで使う。

Adapted from the experiment modules cmcut_refine.py (fit15/candidates/interval_conf/
protected_flags/snap) and extract_features.py (silences/scenes), stdlib only.
Failure isolation: any failure still writes a JSON with errors[] and exits 0.
Only argv misuse exits non-zero.
"""
import json, os, re, subprocess, sys, tempfile, time
from datetime import datetime, timezone, timedelta

SCHEMA = 'cmcut-shadow/1'
POLICY = dict(tokuhou='keep', teikyou='cut', op_ed='keep',
              note='特報=残す、提供=CM扱いで切る (user decision 2026-12-24)')
# Frozen parameters (experiment cmcut-improve-2026-12-24). Do not tune here;
# bump SCHEMA if they change.
PARAMS = dict(noise=-50, silence_d=0.2, min_sil=0.3, scene_floor=0.2, scene_thr=0.4,
              sil_margin=0.5, snap_win=4.0, q_min=0.35, lam_dist=0.04, min_len=10.0,
              stay_tol=1.5, min_score=0.0, tol15=1.5, direction='shrink',
              w15=0, w_per=0, expand_needs_15=False, conf_gate=None, expand_conf=None)
EXTRACTOR = 'ffmpeg silencedetect(-50dB,d=0.2)+scene(scale224x126,gt0.2) threads2; logic=cmcut_refine frozen'
FFMPEG_TIMEOUT = 1800  # seconds per ffmpeg call


# ------------------------------------------------------------ feature extraction
def extract_silences(media, p=PARAMS):
    cmd = ['ffmpeg', '-nostdin', '-v', 'info', '-threads', '2', '-i', media, '-vn',
           '-af', f"silencedetect=noise={p['noise']}dB:d={p['silence_d']}", '-f', 'null', '-']
    r = subprocess.run(cmd, capture_output=True, text=True, errors='replace', timeout=FFMPEG_TIMEOUT)
    if r.returncode != 0:
        raise RuntimeError('silencedetect failed rc=%d: %s' % (r.returncode, r.stderr[-300:]))
    out, st = [], None
    for line in r.stderr.splitlines():
        m = re.search(r'silence_start: (-?[\d.]+)', line)
        if m: st = max(0.0, float(m.group(1)))
        m = re.search(r'silence_end: ([\d.]+) \| silence_duration: ([\d.]+)', line)
        if m and st is not None:
            out.append([round(st, 3), round(float(m.group(1)), 3)]); st = None
    if st is not None:
        out.append([round(st, 3), None])
    return out


def extract_scenes(media, p=PARAMS):
    fd, tmp = tempfile.mkstemp(suffix='.txt', prefix='cmshadow_')
    os.close(fd)
    try:
        vf = f"scale=224:126:flags=fast_bilinear,select='gt(scene,{p['scene_floor']})',metadata=print:file={tmp}"
        cmd = ['ffmpeg', '-nostdin', '-v', 'error', '-threads', '2', '-i', media, '-an', '-sn',
               '-vf', vf, '-f', 'null', '-']
        r = subprocess.run(cmd, capture_output=True, text=True, errors='replace', timeout=FFMPEG_TIMEOUT)
        if r.returncode != 0:
            raise RuntimeError('scene detect failed rc=%d: %s' % (r.returncode, r.stderr[-300:]))
        pts, t = [], None
        with open(tmp) as f:
            for line in f:
                m = re.search(r'pts_time:([\d.]+)', line)
                if m: t = float(m.group(1))
                m = re.search(r'lavfi.scene_score=([\d.]+)', line)
                if m and t is not None:
                    pts.append([round(t, 3), round(float(m.group(1)), 3)])
        return pts
    finally:
        try: os.unlink(tmp)
        except OSError: pass


# ------------------------------------------------------------ logic (from cmcut_refine)
def fit15(length, tol=1.5):
    """1.0 when length is a multiple of 15 s, falling to 0 at `tol` s off."""
    if length < 5:
        return 0.0
    r = length % 15.0
    return max(0.0, 1.0 - min(r, 15.0 - r) / tol)


def candidates(silences, scenes, p=PARAMS):
    """Scene points in/next to a silence span -> [(t, quality)]."""
    sil = [(s, e) for s, e in silences if e is not None and e - s >= p['min_sil']]
    out = []
    for t, score in scenes:
        if score < p['scene_thr']:
            continue
        best = None
        for s, e in sil:
            if s - p['sil_margin'] > t:
                break
            if e + p['sil_margin'] < t:
                continue
            d = 0.0 if s <= t <= e else min(abs(t - s), abs(t - e))
            q = (0.4 * min((e - s) / 1.0, 1.0) + 0.4 * min(score / 0.8, 1.0)
                 + 0.2 * (1.0 - d / p['sil_margin']))
            if best is None or q > best:
                best = q
        if best is not None:
            out.append((t, best))
    return out


def has_sc_near(cands, t, win=6.0, q_min=0.35):
    return any(abs(c - t) <= win and q >= q_min for c, q in cands)


def interval_conf(iv, buckets, duration, protected=False, tol=1.5, cands=None):
    """0..1 score that iv=[s,e] is a real CM break (same formula as cmcut_refine)."""
    s, e = iv
    bs = [b for b in buckets if s <= b['t'] < e] or [b for b in buckets if b['t'] <= s][-1:]
    logos = sorted(b['logo'] for b in bs)
    med, mx = logos[len(logos) // 2], logos[-1]
    sub_rate = sum(b['sub'] for b in bs) / len(bs)
    L = e - s
    t_logo = 1.0 - min(max(med - 0.03, 0.0) / 0.12, 1.0)
    t_max = 1.0 - min(max(mx - 0.05, 0.0) / 0.35, 1.0)
    t_sub = 1.0 - min(sub_rate / 8.0, 1.0)
    t_len = min(max((L - 20.0) / 60.0, 0.0), 1.0)
    t_15 = fit15(L, tol)
    tail = duration - e < 1.0
    t_pos = 1.0 if tail else (0.7 if s < 1.0 else 0.6)
    score = 0.30 * t_logo + 0.15 * t_max + 0.20 * t_sub + 0.10 * t_len + 0.10 * t_15 + 0.15 * t_pos
    if cands is not None:  # boundary-silence term
        n = int(has_sc_near(cands, s)) * (s >= 1.0) + int(has_sc_near(cands, e)) * (not tail)
        need = int(s >= 1.0) + int(not tail)
        score = 0.85 * score + 0.15 * ((n / need) if need else 0.5)
    if protected:
        score -= 0.20
    return max(0.0, min(1.0, score))


def protected_flags(intervals, review):
    """True for intervals whose edge was trimmed by protect() (review[].protected=[s,keep])."""
    prot = [r['protected'] for r in review if isinstance(r, dict)
            and isinstance(r.get('protected'), (list, tuple)) and len(r['protected']) == 2]
    return [any(abs(pr[1] - s) < 1.0 or abs(pr[0] - e) < 1.0 for pr in prot) for s, e in intervals]


def snap_shrink(intervals, duration, cands, p=PARAMS):
    """Shrink-only snap proposal. Interior boundaries only. Returns (intervals, moves).
    A move that would lengthen the CM interval is never taken (expand=false always)."""
    iv = [list(x) for x in intervals]
    moves, n = [], len(iv)
    for i in range(n):
        for kind in ('S', 'E'):
            k = 0 if kind == 'S' else 1
            b = iv[i][k]
            if (kind == 'S' and b < 1.0) or (kind == 'E' and duration - b < 1.0):
                continue
            if kind == 'S':
                lo, hi = (iv[i - 1][1] if i > 0 else 0.0), iv[i][1] - p['min_len']
            else:
                lo, hi = iv[i][0] + p['min_len'], (iv[i + 1][0] if i + 1 < n else duration)
            if any(abs(t - b) <= p['stay_tol'] and q >= p['q_min'] for t, q in cands):
                continue
            L0 = iv[i][1] - iv[i][0]
            best = None
            for t, q in cands:
                dist = abs(t - b)
                if dist > p['snap_win'] or dist < 0.05 or not (lo <= t <= hi) or q < p['q_min']:
                    continue
                L1 = (iv[i][1] - t) if kind == 'S' else (t - iv[i][0])
                if L1 > L0:  # expansion -> forbidden
                    continue
                score = q - p['lam_dist'] * dist
                if best is None or score > best[0]:
                    best = (score, t, q)
            if best is not None and best[0] > p['min_score']:
                _, t, q = best
                nt = round(t, 2)
                nt = max(nt, b) if kind == 'S' else min(nt, b)  # rounding must not expand
                if abs(nt - b) < 0.05:
                    continue
                moves.append(dict(idx=i, kind=kind, old=b, new=nt, q=round(q, 3), expand=False))
                iv[i][k] = nt
    return iv, moves


# ------------------------------------------------------------ record building
def build_record(media, analysis, feats=None, errors=None):
    """Core. feats = {'silence': [[s,e|None]..], 'scenes': [[t,score]..]} or None
    (None -> conf/snap left empty, since conf must include the boundary-silence term)."""
    errors = errors if errors is not None else []
    cm = [list(x) for x in analysis.get('cm_intervals', [])]
    duration = float(analysis.get('duration') or 0.0)
    buckets, review = analysis.get('buckets', []), analysis.get('review', [])
    cands = candidates(feats['silence'], feats['scenes']) if feats else None
    prot = protected_flags(cm, review)
    ivs = []
    for (s, e), pr in zip(cm, prot):
        conf = None
        if cands is not None:
            try:
                conf = round(interval_conf([s, e], buckets, duration, pr, PARAMS['tol15'], cands), 3)
            except Exception as ex:
                errors.append('conf[%s,%s]: %r' % (s, e, ex))
        ivs.append(dict(s=s, e=e, conf=conf, fit15=round(fit15(e - s, PARAMS['tol15']), 3), protected=pr))
    snap = dict(intervals=[], moves=[])
    if cands is not None:
        try:
            siv, moves = snap_shrink(cm, duration, cands)
            snap = dict(intervals=siv, moves=moves)
        except Exception as ex:
            errors.append('snap: %r' % (ex,))
    # Teacher-AI boundary queue + detailed policy (cm_shadow.py). Record
    # only: a later external pass extracts contact sheets (strip) per queue
    # entry and fills teacher{}. Non-fatal if cm_shadow is unavailable.
    queue, teacher_policy, cand_conf = [], None, []
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import cm_shadow
        provider = None
        if feats:
            provider = lambda t: {'silences': feats['silence'],
                                  'scenes': feats['scenes']}
        shadow = cm_shadow.build_shadow(
            duration, buckets, analysis.get('candidate_intervals', []), cm,
            review, analysis.get('program_intervals', []),
            feature_provider=provider,
            source_name=os.path.basename(str(media)),
            enabled=provider is not None)
        queue = shadow.get('boundary_queue', [])
        teacher_policy = shadow.get('policy')
        cand_conf = shadow.get('candidate_confidence', [])
        if shadow.get('errors'):
            errors.append('boundary_queue: %r' % (shadow['errors'],))
    except Exception as ex:
        errors.append('boundary_queue: %r' % (ex,))
    return dict(schema=SCHEMA, media=os.path.basename(str(media)), media_path=str(media),
                extractor=EXTRACTOR, duration=duration,
                policy=dict(POLICY), teacher_policy=teacher_policy,
                params=dict(PARAMS), cm_intervals=cm, intervals=ivs,
                candidate_confidence=cand_conf, boundary_queue=queue,
                snap_proposal=snap,
                feature_counts=dict(silences=len(feats['silence']) if feats else None,
                                    scenes=len(feats['scenes']) if feats else None,
                                    candidates=len(cands) if cands is not None else None))


def write_atomic(path, obj):
    tmp = '%s.tmp.%d' % (path, os.getpid())
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def run(media, analysis_path, out_path, extractor=None, outcome=None):
    """Never raises: always writes out_path (best effort)."""
    t0, errors = time.time(), []
    rec = None
    try:
        with open(analysis_path, encoding='utf-8') as f:
            analysis = json.load(f)
        feats = None
        try:
            ex_fn = extractor or (lambda m: dict(silence=extract_silences(m), scenes=extract_scenes(m)))
            feats = ex_fn(media)
        except Exception as ex:
            errors.append('features: %r' % (ex,))
        rec = build_record(media, analysis, feats, errors)
    except Exception as ex:
        errors.append('fatal: %r' % (ex,))
    if rec is None:  # minimal record carrying the policy even on total failure
        rec = dict(schema=SCHEMA, media=os.path.basename(str(media)), media_path=str(media),
                   extractor=EXTRACTOR, duration=None,
                   policy=dict(POLICY), teacher_policy=None,
                   params=dict(PARAMS), cm_intervals=[], intervals=[],
                   candidate_confidence=[], boundary_queue=[],
                   snap_proposal=dict(intervals=[], moves=[]),
                   feature_counts=dict(silences=None, scenes=None, candidates=None))
    jst = timezone(timedelta(hours=9))
    rec['created_at'] = datetime.now(jst).isoformat(timespec='seconds')
    rec['elapsed_s'] = round(time.time() - t0, 1)
    rec['errors'] = errors
    rec['production_outcome'] = outcome  # {cm_applied, encode_code, sanity} from caller; None=unknown
    try:
        if errors and os.path.exists(out_path):
            try:
                prev = json.load(open(out_path, encoding='utf-8'))
                if not prev.get('errors'):
                    print('cmcut_shadow: keeping previous good record, not overwriting with error record', file=sys.stderr)
                    return rec
            except Exception:
                pass
        write_atomic(out_path, rec)
    except Exception as ex:
        print('cmcut_shadow: write failed: %r' % (ex,), file=sys.stderr)
    return rec


def main(argv):
    if len(argv) not in (4, 5):
        print('usage: cmcut_shadow.py <media> <analysis.json> <out.shadow.json> [outcome-json]', file=sys.stderr)
        return 2
    outcome = None
    if len(argv) == 5:
        try:
            outcome = json.loads(argv[4])
        except Exception:
            outcome = {'unparsed': argv[4][:200]}
    try:
        rec = run(argv[1], argv[2], argv[3], outcome=outcome)
        print('cmcut_shadow: ok' if not rec['errors']
              else 'cmcut_shadow: errors=%d %s' % (len(rec['errors']), rec['errors'][0]))
    except BaseException as ex:  # last resort; encode must never break
        print('cmcut_shadow: unexpected %r' % (ex,), file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
