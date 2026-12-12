#!/usr/bin/env node
'use strict';
// B0 step 6 (S6): build the rig from a See-Through PSD in Node and print the
// anchors, the warnings and each layer's role.
//
//   node tests/js/inspect_fixture.js [psdPath] [--no-generic] [--json]
//
// psdPath defaults to tests/fixtures/local/character.psd. The rig is built the
// way the companion's PSD worker builds it (tests/js/helpers/psd.js), with the
// built-in generic closed eyes and mouth unless --no-generic is given.
// Exit code: 0 when the face, both eyes and the mouth are found; 1 when one is
// missing (S6 decision rule: retry B0 step 4 with tblr_split true); 2 on error.
// Not a test file: `node --test` does not pick it up.
const fs = require('node:fs');
const path = require('node:path');

const args = process.argv.slice(2);
const flags = new Set(args.filter(a => a.startsWith('--')));
const file = path.resolve(args.find(a => !a.startsWith('--')) || path.join(__dirname, '..', 'fixtures', 'local', 'character.psd'));

function fmt(v) {
  if (typeof v === 'number') return Number.isInteger(v) ? String(v) : v.toFixed(2);
  if (v && typeof v === 'object') return '{' + Object.entries(v).map(([k, x]) => k + ': ' + fmt(x)).join(', ') + '}';
  return String(v);
}
function pad(s, n) { s = String(s); return s.length >= n ? s : s + ' '.repeat(n - s.length); }

function main() {
  if (!fs.existsSync(file)) {
    console.error('No PSD at ' + file);
    console.error('B0 step 4 saves the fixture to tests/fixtures/local/character.psd, or pass a path.');
    return 2;
  }
  const { rigFromPsdFile } = require('./helpers/psd.js');
  const Core = require('../../static/js/character-rig-core.js');
  const generic = !flags.has('--no-generic');
  const t0 = Date.now();
  let built;
  try {
    built = rigFromPsdFile(file, { generic });
  } catch (err) {
    console.error('Could not build the rig: ' + (err && err.message ? err.message : err));
    return 2;
  }
  const ms = Date.now() - t0;
  const { rig, pre, id } = built;
  const found = Core.detect(rig);
  const roles = rig.layers.map(p => ({
    z: p.z, role: Core.roleOf(p), side: p.side, name: p.name, source: p.source, fade: p.fade, group: p.group,
    phys: p.phys, strands: p.strands ? p.strands.length : 0, box: [p.x, p.y, p.w, p.h], depth: p.depth,
    synthetic: !!p.synthetic, unknown: !!p.unknown
  }));

  if (flags.has('--json')) {
    console.log(JSON.stringify({
      file, bytes: fs.statSync(file).size, modelId: id, canvas: rig.canvas, cleaned: pre, synth: rig.synth, generic,
      detection: found, warnings: rig.warnings.map(w => ({ text: w, english: Core.translateWarning(w) })),
      anchors: rig.anchors, layers: roles, buildMs: ms
    }, null, 2));
    return found.ok ? 0 : 1;
  }

  const yes = b => (b ? 'FOUND  ' : 'MISSING');
  console.log('PSD:        ' + file + ' (' + fs.statSync(file).size + ' bytes)');
  console.log('modelId:    ' + id + '   (RigRuntime.fingerprint; settings files must carry this)');
  console.log('canvas:     ' + rig.canvas.w + ' x ' + rig.canvas.h + ' px, ' + rig.layers.length + ' rig parts, built in ' + ms + ' ms');
  console.log('cleaned:    noise removed from ' + pre.noisy + ' of ' + pre.layers + ' image layers');
  console.log('generic:    ' + (generic ? 'on' : 'off') + '; synthesised closed eyes: ' + (rig.synth.eye ? 'yes' : 'no') + ', closed mouth: ' + (rig.synth.mouth ? 'yes' : 'no'));
  console.log('');
  console.log('S6 detection');
  console.log('  face   ' + yes(found.face) + (found.face ? '' : '  (canvas-centre fallback in use)'));
  console.log('  eyeL   ' + yes(found.eyeL) + '  (image-left eye, the character\'s right)');
  console.log('  eyeR   ' + yes(found.eyeR) + '  (image-right eye, the character\'s left)');
  console.log('  mouth  ' + yes(found.mouth) + (found.mouth ? '' : '  (fallback mouth box in use)'));
  console.log('  result ' + (found.ok ? 'PASS: face, both eyes and the mouth were found'
    : 'FAIL: per the S6 rule, run B0 step 4 once more with tblr_split true and compare'));
  console.log('');
  console.log('Warnings (' + rig.warnings.length + ')');
  if (!rig.warnings.length) console.log('  none');
  for (const w of rig.warnings) console.log('  - ' + Core.translateWarning(w) + '\n      [' + w + ']');
  console.log('');
  console.log('Anchors (PSD pixels)');
  for (const [k, v] of Object.entries(rig.anchors)) console.log('  ' + pad(k, 11) + fmt(v));
  console.log('');
  console.log('Layers (draw order, bottom first)');
  console.log('  ' + pad('z', 4) + pad('role', 13) + pad('side', 5) + pad('fade', 11) + pad('group', 6) + pad('phys', 6) + pad('strands', 8) + pad('x,y,w,h', 20) + pad('depth', 6) + 'source / notes');
  for (const r of roles) {
    const notes = [r.source ? '"' + r.source + '"' : '(no source layer)'];
    if (r.synthetic) notes.push('synthesised from generic parts');
    if (r.unknown) notes.push('unknown name, follows the ' + r.group);
    console.log('  ' + pad(r.z, 4) + pad(r.role, 13) + pad(r.side || '-', 5) + pad(r.fade || '-', 11) + pad(r.group, 6) + pad(r.phys || '-', 6)
      + pad(r.strands || '-', 8) + pad(r.box.join(','), 20) + pad(r.depth.toFixed(2), 6) + notes.join('; '));
  }
  return found.ok ? 0 : 1;
}

process.exitCode = main();
