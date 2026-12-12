'use strict';
// Builds the rig from the real See-Through PSD recorded by B0 step 4
// (tests/fixtures/local/character.psd, git-ignored) and checks that the face,
// both eyes and the mouth are found (plan B0 S6 / B5 "Done when").
// Skips with a message when the fixture is absent.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

// CHARACTER_FIXTURE_PSD overrides the path (for another character, or to check the skip).
const FIXTURE = path.resolve(process.env.CHARACTER_FIXTURE_PSD || path.join(__dirname, '..', 'fixtures', 'local', 'character.psd'));
const present = fs.existsSync(FIXTURE);
const SKIP = present ? false
  : 'fixture ' + path.relative(process.cwd(), FIXTURE) + ' is absent (B0 step 4 records tests/fixtures/local/character.psd; it is git-ignored). Skipping.';
if (!present) console.log(SKIP);

let cached = null;
function load() {
  if (!cached) {
    const { rigFromPsdFile } = require('./helpers/psd.js');
    cached = rigFromPsdFile(FIXTURE);
  }
  return cached;
}
const isNum = v => typeof v === 'number' && Number.isFinite(v);

test('fixture PSD: face, both eyes and mouth anchors are found', { skip: SKIP }, () => {
  const Core = require('../../static/js/character-rig-core.js');
  const { rig, id } = load();
  assert.match(id, /^[0-9a-f]+-[0-9a-f]+-[0-9a-f]+$/);
  const found = Core.detect(rig);
  assert.equal(found.face, true, 'face layer');
  assert.equal(found.eyeL, true, 'left eye anchor (eyewhite found left of the face centre)');
  assert.equal(found.eyeR, true, 'right eye anchor');
  assert.equal(found.mouth, true, 'mouth_open / mouth_close layer');
  // Rigger's own fallbacks were not used.
  for (const w of rig.warnings) {
    assert.ok(!/^face レイヤーがありません|^目のアンカーが不完全です|^mouth_open \/ mouth_close がありません/.test(w), Core.translateWarning(w));
  }
  const a = rig.anchors;
  for (const k of ['cx', 'cy', 'x0', 'x1', 'y0', 'y1']) assert.ok(isNum(a.face[k]) && isNum(a.mouth[k]), k);
  for (const s of ['eyeL', 'eyeR']) for (const k of ['x0', 'x1', 'y0', 'y1', 'icx', 'icy', 'closeY']) assert.ok(isNum(a[s][k]), s + '.' + k);
  // Plausible placement: eyes side by side inside the face box, mouth below the eyes.
  assert.ok(a.eyeL.icx < a.face.cx && a.face.cx < a.eyeR.icx, 'eyes either side of the face centre');
  for (const s of ['eyeL', 'eyeR']) {
    assert.ok(a[s].icx > a.face.x0 && a[s].icx < a.face.x1 && a[s].icy > a.face.y0 && a[s].icy < a.face.y1, s + ' iris centre inside the face box');
  }
  assert.ok(a.mouth.cy > Math.max(a.eyeL.icy, a.eyeR.icy), 'mouth below the eyes');
  assert.ok(a.mouth.cx > a.face.x0 && a.mouth.cx < a.face.x1, 'mouth within the face width');
  assert.ok(isNum(a.faceScale) && a.faceScale > 0);
  for (const p of rig.layers) assert.equal(p.img.data.length, p.w * p.h * 4, p.name);
});

test('fixture PSD: the rig core animates it without NaN and lip sync opens the mouth', { skip: SKIP }, () => {
  const Core = require('../../static/js/character-rig-core.js');
  const { mulberry32 } = require('./helpers/synthetic.js');
  const { rig, id } = load();
  const core = Core.create(rig, { modelId: id, random: mulberry32(3) });
  let now = 5000, mouth = 0;
  for (let i = 0; i < 180; i++) {
    const e = core.step(now, 1 / 60, { pointer: { x: Math.sin(i / 20), y: 0.2 }, speech: { level: i < 120 ? 0.9 : 0, vowel: 'a', at: now } });
    const f = core.frame(e);
    for (const L of f.updated) for (let k = 0; k < L.cur.length; k++) assert.ok(Number.isFinite(L.cur[k]), 'frame ' + i + ' ' + L.id);
    if (i === 119) mouth = Math.max(0, ...f.items.filter(it => it.L.bn === 'mouth_open').map(it => it.alpha));
    now += 1000 / 60;
  }
  assert.ok(mouth > 0.9, 'open-mouth alpha while speaking: ' + mouth);
  const f = core.frame();
  assert.ok(!f.items.some(it => it.L.bn === 'mouth_open' && it.alpha >= 0.1), 'mouth closed after speech');
  assert.equal(f.masks.length, 2, 'both eye-white masks');
});
