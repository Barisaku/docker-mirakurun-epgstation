#!/usr/bin/env node
// Verify encoded file against source TS before deleting TS.
// Exit 0 = pass (safe to delete TS), 1 = fail (keep TS). JSON to stdout.
const { execFileSync } = require('child_process');
const fs = require('fs');

function probe(path) {
  const out = execFileSync('ffprobe', ['-v','error','-show_format','-show_streams','-of','json', path],
    { encoding: 'utf8', timeout: 120000 });
  return JSON.parse(out);
}
function main() {
  const [ts, enc] = process.argv.slice(2);
  const decode = !process.argv.includes('--no-decode');
  const expIdx = process.argv.indexOf('--expected');
  const expected = expIdx >= 0 ? parseFloat(process.argv[expIdx+1]) : null;
  const reasons = [];
  if (!fs.existsSync(enc) || fs.statSync(enc).size < 1000000) {
    console.log(JSON.stringify({pass:false, reasons:['encoded missing or too small']})); process.exit(1);
  }
  if (fs.existsSync(ts) && fs.statSync(enc).size < fs.statSync(ts).size * 0.03)
    reasons.push('encoded suspiciously small vs TS');
  let ep, tp = null;
  try { ep = probe(enc); } catch (e) {
    console.log(JSON.stringify({pass:false, reasons:['ffprobe failed']})); process.exit(1);
  }
  try { tp = probe(ts); } catch (e) { reasons.push('TS probe failed (cannot verify)'); }
  const edur = parseFloat(ep.format.duration || 0);
  if (!isFinite(edur) || edur <= 0) reasons.push('encoded duration invalid');
  if (tp) {
    const tdur = parseFloat(tp.format.duration || 0);
    if (!isFinite(tdur) || tdur <= 0) reasons.push('TS duration invalid');
    else {
      const exp = (expected && isFinite(expected) && expected > 0) ? expected : tdur;
      if (Math.abs(exp - edur) > Math.max(2.0, exp * 0.005))
        reasons.push(`duration mismatch expected=${exp.toFixed(1)}s enc=${edur.toFixed(1)}s`);
    }
  }
  for (const st of ep.streams.filter(x => x.codec_type === 'video' || x.codec_type === 'audio')) {
    const sd = parseFloat(st.duration || 0);
    if (isFinite(sd) && sd > 0 && edur - sd > 5) reasons.push(`${st.codec_type} stream ends early (${sd.toFixed(1)}s vs ${edur.toFixed(1)}s)`);
  }
  const v = ep.streams.filter(s => s.codec_type === 'video');
  const a = ep.streams.filter(s => s.codec_type === 'audio');
  if (!v.length) reasons.push('no video stream');
  else if (!['h264','hevc','av1'].includes(v[0].codec_name)) reasons.push(`unexpected video codec ${v[0].codec_name}`);
  else if ((v[0].height || 0) < 720) reasons.push(`height too small ${v[0].height}`);
  if (!a.length) reasons.push('no audio stream');
  const s = ep.streams.filter(x => x.codec_type === 'subtitle');
  if (tp) {
    const ta = tp.streams.filter(x => x.codec_type === 'audio');
    const tsub = tp.streams.filter(x => x.codec_type === 'subtitle');
    if (a.length < ta.length) reasons.push(`audio streams lost ts=${ta.length} enc=${a.length}`);
    if (tsub.length && !s.length) reasons.push('subtitle stream lost');
  }
  if (decode && !reasons.length) {
    const args = ['-v','error','-xerror','-nostdin'];
    if (fs.existsSync('/dev/dri/renderD128')) args.push('-hwaccel','vaapi','-hwaccel_device','/dev/dri/renderD128');
    args.push('-i', enc, '-map','0:v','-map','0:a?', '-f','null','-');
    const { spawnSync } = require('child_process');
    const dec = spawnSync('ffmpeg', args, { encoding: 'utf8', timeout: 3600000 });
    const decErr = (dec.stderr || '').split('\n').filter(l => l.trim());
    if (dec.status !== 0 || decErr.length) {
      reasons.push(`decode errors: ${decErr.length ? decErr[decErr.length-1] : 'exit ' + dec.status}`);
    }
    try {
      if (false) execFileSync('ffmpeg', args);
    } catch (e) {
      const errs = (e.stderr || '').split('\n').filter(l => l.trim());
      reasons.push(`decode failed: ${errs.length ? errs[errs.length-1] : e.message}`);
    }
  }
  const ok = reasons.length === 0;
  console.log(JSON.stringify({pass: ok, reasons, duration: edur,
    video: v.length ? v[0].codec_name : null, audio_streams: a.length}));
  process.exit(ok ? 0 : 1);
}
main();
