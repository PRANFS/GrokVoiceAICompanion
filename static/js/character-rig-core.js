/*!
 * Grok Voice AI Companion — character-rig-core.js
 *
 * UI-free, DOM-free, GL-free animation core for custom 2D characters.
 * Ported from Anime2.5DRig lib/app.js
 *   https://github.com/852wa/Anime2.5DRig
 *   commit 7ddbd9943ea3152561b3dc8348fd752c850f3e95
 * This is a port, not a rewrite: the maths, constants and order of operations
 * are copied from upstream, and upstream identifiers are kept so the two files
 * can be diffed. Every deliberate difference is marked "// PORT: <why>".
 *
 * Upstream licence (applies to the ported code):
 *
 *   MIT License
 *
 *   Copyright (c) 2026 hakoniwa
 *
 *   Permission is hereby granted, free of charge, to any person obtaining a copy
 *   of this software and associated documentation files (the "Software"), to deal
 *   in the Software without restriction, including without limitation the rights
 *   to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 *   copies of the Software, and to permit persons to whom the Software is
 *   furnished to do so, subject to the following conditions:
 *
 *   The above copyright notice and this permission notice shall be included in all
 *   copies or substantial portions of the Software.
 *
 *   THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 *   IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 *   FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 *   AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 *   LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 *   OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 *   SOFTWARE.
 *
 * ---------------------------------------------------------------------------
 * LOADING
 *   Browser: <script> after the vendored rigger.js and runtime.js; defines
 *   window.CharacterRigCore. Node: require() returns the same object and loads
 *   ../vendor/anime25drig/rigger.js and runtime.js itself.
 *
 * STATIC API (CharacterRigCore.*)
 *   create(rig, options) -> core       one independent instance per character
 *   PARAMS / DEFAULTS                   upstream P / DEFAULTS (36 parameters)
 *   RANGES                              {param: [min, max]} from the <input type="range">
 *                                       min/max in upstream index.html
 *   PRESETS, PRESET_ORDER               upstream expression presets
 *   AUTO_DEFAULTS                       companion defaults: idle, blink, rand, mouse,
 *                                       phys on; talk, mic, cam off
 *   LIP_SYNC                            default lip-sync constants (see below)
 *   SOURCE                              {repo, commit, file}
 *   roleOf(part)                        upstream's L.bn for a rig part, e.g. 'eyewhite'
 *   detect(rig)                         {face, eyeL, eyeR, eyes, mouth, ok} booleans (S6)
 *   translateWarning(text)              English text for a Rigger.buildRig warning
 *   checkSettings(value, modelId, {anyModel?}) -> {ok, reason, message?}
 *                                       the checks of applySettings() (same reason
 *                                       codes) without a loaded character, against
 *                                       a PSD fingerprint; layer records are checked
 *                                       for shape only. B8 runs it before storing.
 *   createFingerprint() -> {update(chunk), digest()}
 *                                       RigRuntime.fingerprint() over chunks (a fetch
 *                                       stream); digest() equals fingerprint(whole file)
 *
 * create(rig, options)
 *   rig: the object Rigger.buildRig returns (as posted by the PSD worker).
 *   options (all optional):
 *     modelId   RigRuntime.fingerprint() of the exact layers.psd bytes (or the
 *               worker's `id`). Needed by applySettings() to accept a settings
 *               file; without it every file reports 'model-mismatch'.
 *     random    () => number in [0, 1). Default Math.random. Inject a seeded RNG
 *               in tests: the blink and glance timers are its only consumers.
 *     auto      partial {idle, blink, rand, talk, mouse, phys} overriding AUTO_DEFAULTS.
 *     lipSync   partial LIP_SYNC overriding the defaults (tuning in B9).
 *   Throws an English Error when the rig is malformed.
 *
 * INSTANCE API (core.*)
 *   step(now, dt, inputs) -> e
 *     Port of upstream animate(). now: animation clock in ms (upstream passes
 *     its simulation time, which advances by dt*1000 each frame; any monotonic
 *     ms clock works). If `now` jumps backwards (for example the avatar restarts
 *     its clock on show()), the blink, glance and mood timers and the stored
 *     setSpeech() stamp are shifted by the same amount, so nothing stalls.
 *     dt: seconds since the previous step; clamped to [0, 0.05] as upstream
 *     tick() does.
 *     inputs = {
 *       pointer: {x, y} | null   -1..1 around the canvas centre, SCREEN axes:
 *                                x +1 = right edge, y +1 = BOTTOM edge (upstream's
 *                                mouse convention); clamped to -1.5..1.5 as upstream.
 *                                null or missing = pointer not over the stage.
 *       speech:  {level, vowel, at} | null   optional. level 0..1 (the audio
 *                                client's intensity), vowel 'a'|'i'|'u'|'e'|'o'|null,
 *                                at = timestamp in the SAME clock as `now`.
 *                                Omit `speech` to use the value stored by setSpeech().
 *     }
 *     Returns the evaluated parameters e: every PARAMS key (smoothed), plus
 *     breath, breathHead, irisBounceX, irisBounceY. Also kept as core.lastFrame.
 *   frame(e = core.lastFrame) -> {width, height, background, masks, items, updated}
 *     Port of upstream render(), without the GL calls. Deforms every layer
 *     that will be drawn (or is an iris mask) into L.cur.
 *       width, height  the PSD canvas size: the drawing buffer must be this size
 *       background     [0,0,0,0] (transparent, premultiplied)
 *       masks          [{L, side:'L'|'R'}]               eye-white masks
 *       items          [{L, alpha, clip:'L'|'R'|null}]   draw order, bottom first
 *       updated        [L]  layers whose L.cur changed: call
 *                      renderer.positions(L, L.cur) for each, then
 *                      renderer.draw(frame) (the same object). If draw() throws
 *                      the mask error, set frame.masks = [] and draw again, and
 *                      keep masks off from then on (upstream app.js render()).
 *   setSpeech(level, vowel)   store speech stamped with core.time (the last step's
 *                             `now`), so the caller needs no clock of its own.
 *                             Use this from setLipSync(value, vowel). The level is
 *                             held until the next call (see LIP SYNC).
 *   setMood(name | null, {holdMs}?) -> active mood (name or null)
 *                             Conversation mood (plan B7). name in PRESET_ORDER;
 *                             null, '' or 'neutral' clears it; unknown names are
 *                             ignored. Not in upstream: the preset's offsets from
 *                             'neutral' are added to the targets every step, EXCEPT
 *                             mouthOpen, so lip sync alone drives the mouth and the
 *                             mouth closes in silence; automatic blinking continues;
 *                             parameters (T) are not changed, so clearing the mood
 *                             restores any tuning. holdMs > 0: the mood clears
 *                             itself holdMs after the next step (core clock). An
 *                             active preset (setPreset / settings) takes precedence.
 *   setPreset(name | null)    name in PRESET_ORDER; null clears the active preset
 *                             (neutral values, as upstream's toggle-off). Returns
 *                             the active preset. This is upstream's editor preset:
 *                             any active preset, 'neutral' included, suspends
 *                             automatic blinking, and usume / surprise / winkL /
 *                             winkR set mouthOpen (1 / 0.75 / 0.4 / 0.4), which lip
 *                             sync cannot close (mouth = max(target, speech)). Use
 *                             null to return to the idle face, and setMood() for
 *                             conversation moods.
 *   togglePreset(name)        upstream togglePreset() semantics.
 *   setParam(key, value)      like moving an upstream slider (clamped, snapped to
 *                             0.01, clears the active preset). Returns false for
 *                             unknown keys or non-finite values.
 *   setAuto(key, bool)        key in idle, blink, rand, talk, mouse, phys. 'talk'
 *                             is accepted for settings compatibility but does nothing
 *                             (random talking is not ported).
 *   resetParams()             all parameters back to DEFAULTS, preset cleared.
 *   setAnchorOffsets(obj)     {face|eyeL|eyeR|eyeLClose|eyeRClose|mouth|neck|chest:
 *                             {dx?,dy?}} in PSD pixels, cleaned by RigRuntime.anchors.
 *   applySettings(value, {anyModel?, auto?}) -> {ok, reason, message?, ...}
 *     value: an upstream settings export (format 'anime25d-settings', version 1
 *     or 2; object or JSON string). Validated by the vendored RigRuntime.settings
 *     against options.modelId. On success applies parameters, preset, layer
 *     visibility/opacity/depth/order and anchor offsets and returns
 *     {ok:true, reason:null, missingLayers, unknownLayers, preset, background}.
 *     Auto toggles are applied only with {auto:true}. On failure nothing changes
 *     and it returns {ok:false, reason, message}, reason one of
 *       'format'          not a settings file
 *       'model-mismatch'  settings for a different PSD (the B8 toast)
 *       'invalid'         malformed values (message: upstream's Japanese text)
 *   mesh(L) -> {positions, uvs, indices, img}
 *     What renderer.upload needs: positions = L.cur (Float32Array, pixels),
 *     uvs (Float32Array), indices (Uint16Array), img = the rig part's
 *     {width, height, data: Uint8ClampedArray} (straight alpha). Upload with
 *       renderer.upload(L, {positions:m.positions, uvs:m.uvs, indices:m.indices,
 *                           image:new ImageData(m.img.data, m.img.width, m.img.height)})
 *     On webglcontextrestored: renderer.init(), then upload every layer again.
 *     On teardown: renderer.dispose(L) for every layer.
 *   Read-only state: layers (draw order; each L has id 'z:name', name, source,
 *     bn (role), side, fade, group, phys, x, y, w, h, z, depth, opacity, visible,
 *     base, cur, uv, idx; the renderer adds its GL handles to the same object),
 *     canvas {w, h}, anchors (current, offsets applied), baseAnchors,
 *     anchorOffsets, params (targets, upstream T), current (smoothed, upstream
 *     cur), auto, activePreset, activeMood, lastFrame, time, modelId, rig,
 *     hasEyeClose2.
 *
 * PARAMETER NAMES (upstream's names are kept)
 *   mouth  mouthOpen 0..1 (crossfades mouth_open / mouth_close above
 *          0.05+mouthEase*0.35), mouthForm -1..1 (smile/frown of the open mouth),
 *          mouthScale 0.5..1.5, mouthEase, mouthCY, mouthCAng
 *   eyes   eyeOpenL, eyeOpenR 0..1 (L/R = image-left/right, i.e. rig side 'L' is
 *          the character's right eye), eyeX, eyeY (gaze), eyeEase, irisScale,
 *          eyeScaleL, eyeScaleR, eyeCY, eyeCAng; brow, browAngL/R/Sym
 *   head   angleX (turn, + = towards image right), angleY (+ = up), angleZ (tilt),
 *          body (torso lean)
 *
 * LIP SYNC (inside step(); replaces upstream's microphone input)
 *   The level is held until the next value arrives, as Live2DAvatar.setLipSync
 *   does. websocket-client.js sends ONE level per playback buffer, at its start
 *   (61 to 2874 ms long, median 489 ms, in the recorded Grok Voice 3.0 session),
 *   and explicit zeros when playback stops: queue empty (+0, +100, +200 ms),
 *   flushAudioQueue(), and app.js setLipSync(0) when the assistant stops
 *   speaking. So silence closes the mouth through those zeros. The plan's
 *   150 ms stale rule closed the mouth while a buffer was still playing; the
 *   stale window is now only a safety net for a lost zero: the level counts as
 *   0 once |now - at| > LIP_SYNC.staleMs (5000; longer than any recorded buffer).
 *   open = clamp((level - 0.08) / 0.6, 0, 1); target mouthOpen = max(target, open).
 *   While open > 0 the vowel shapes the mouth: i +0.45, e +0.30 on mouthForm;
 *   o -0.25, u -0.40 on mouthForm with mouthScale x0.92; a unchanged.
 *   Upstream's per-parameter smoothing (1 - exp(-dt*14)) does the easing.
 */
(function (root, factory) {
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = factory(root, require('../vendor/anime25drig/rigger.js'), require('../vendor/anime25drig/runtime.js'));
  } else {
    root.CharacterRigCore = factory(root, root.Rigger, root.RigRuntime);
  }
})(typeof self !== 'undefined' ? self : this, function (root, RiggerArg, RigRuntimeArg) {
'use strict';
const SOURCE = Object.freeze({repo: 'https://github.com/852wa/Anime2.5DRig', commit: '7ddbd9943ea3152561b3dc8348fd752c850f3e95', file: 'lib/app.js'});

// PORT: upstream reads window.RigRuntime / window.Rigger at load. Here they are
// resolved when first needed, so a wrong <script> order gives a clear error.
let RT = RigRuntimeArg || null, Rigger = RiggerArg || null;
function requireDeps() {
  if (!Rigger && root) Rigger = root.Rigger || null;
  if (!RT && root) RT = root.RigRuntime || null;
  if (!Rigger || !RT) throw new Error('CharacterRigCore: load static/vendor/anime25drig/rigger.js and runtime.js before character-rig-core.js');
}

const clamp=(v,a,b)=>v<a?a:v>b?b:v;
function smooth(t){t=clamp(t,0,1);return t*t*(3-2*t);}
const own=(o,k)=>Object.prototype.hasOwnProperty.call(o,k);

// ---------- parameters ----------
const P={angleX:0,angleY:0,angleZ:0,eyeOpenL:1,eyeOpenR:1,eyeX:0,eyeY:0,brow:0,
  mouthOpen:0,mouthForm:0,mouthCY:0,body:0,physAmp:2,soft:2,
  browAngL:0,browAngR:0,browAngSym:0,bangL:0,bangC:0,bangR:0,
  armY:0,armPos:0,bust:2.5,bustY:1,irisScale:1,mouthEase:0.72,eyeEase:0.3,
  fhAmp:2,fhSoft:0.4,eyeCY:0,eyeCAng:0,mouthCAng:0,eyeScaleL:1,eyeScaleR:1,mouthScale:1,accAmp:1};
const DEFAULTS=Object.assign({},P);
// PORT: upstream reads these from the min/max of each <input type="range"> in
// index.html (sliders maps input IDs to keys; bindRange stores [min, max] in
// parameterRanges). Copied here in P order. Every slider has step 0.01 and an
// initial value equal to P, so upstream's T starts equal to P as well.
const RANGES={angleX:[-1,1],angleY:[-1,1],angleZ:[-1,1],eyeOpenL:[0,1],eyeOpenR:[0,1],eyeX:[-1,1],eyeY:[-1,1],brow:[-1,1],
  mouthOpen:[0,1],mouthForm:[-1,1],mouthCY:[-1,1],body:[-1,1],physAmp:[0,3],soft:[0,3],
  browAngL:[-1,1],browAngR:[-1,1],browAngSym:[-1,1],bangL:[-1,1],bangC:[-1,1],bangR:[-1,1],
  armY:[-1,1],armPos:[-1,1],bust:[0,4],bustY:[-3,3],irisScale:[0.5,1.3],mouthEase:[0,1],eyeEase:[0,1],
  fhAmp:[0,3],fhSoft:[0,2],eyeCY:[-1,1],eyeCAng:[-1,1],mouthCAng:[-1,1],eyeScaleL:[0.5,1.5],eyeScaleR:[0.5,1.5],mouthScale:[0.5,1.5],accAmp:[0,3]};
const STEP=0.01;
// PORT: emulates the <input type="range"> value sanitisation that upstream's
// setSlider gets from the browser (clamp to [min, max], snap to min + n*step).
function sliderValue(key,value){
  const r=RANGES[key],v=clamp(value,r[0],r[1]);
  return clamp(Number((r[0]+Math.round((v-r[0])/STEP)*STEP).toFixed(2)),r[0],r[1]);
}
// PORT: companion defaults instead of upstream's {idle,blink,rand,talk:!OBS_MODE,
// mouse:false,mic:false,phys,cam:false}: the pointer is followed, and random
// talking stays off because it would fight real lip sync.
const AUTO_DEFAULTS={idle:true,blink:true,rand:true,talk:false,mouse:true,mic:false,phys:true,cam:false};
const AUTO_KEYS=['idle','blink','rand','talk','mouse','phys'];

const PRESET_ORDER=['neutral','smile','usume','surprise','jito','winkL','winkR'];
const presets={
  neutral:{eyeOpenL:1,eyeOpenR:1,brow:0,mouthOpen:0,mouthForm:0,irisScale:1},
  smile:{eyeOpenL:0,eyeOpenR:0,brow:0.45,mouthOpen:0,mouthForm:0.9,irisScale:1},
  usume:{eyeOpenL:0.5,eyeOpenR:0.5,brow:0.35,mouthOpen:1,mouthForm:0.8,irisScale:1},
  surprise:{eyeOpenL:1,eyeOpenR:1,brow:1,mouthOpen:0.75,mouthForm:-0.1,irisScale:0.7},
  jito:{eyeOpenL:0.4,eyeOpenR:0.4,brow:-0.6,mouthOpen:0,mouthForm:-0.4,irisScale:1},
  winkL:{eyeOpenL:0,eyeOpenR:1,brow:0.2,mouthOpen:0.4,mouthForm:0.7,irisScale:1},
  winkR:{eyeOpenL:1,eyeOpenR:0,brow:0.2,mouthOpen:0.4,mouthForm:0.7,irisScale:1}};

// Lip sync (plan B5). Tune by eye in B9 through options.lipSync.
// staleMs: the plan's 150 ms assumed a level about every frame; the audio client
// sends one per playback buffer (up to 2874 ms recorded) and explicit zeros at
// the end, so the level is held and staleMs is only a safety net (header, LIP SYNC).
const LIP_SYNC={staleMs:5000,gate:0.08,span:0.6,
  vowels:{a:{form:0,scale:1},i:{form:0.45,scale:1},e:{form:0.30,scale:1},o:{form:-0.25,scale:0.92},u:{form:-0.40,scale:0.92}}};
function lipSyncConfig(o){
  const c={staleMs:LIP_SYNC.staleMs,gate:LIP_SYNC.gate,span:LIP_SYNC.span,vowels:{}};
  for(const v in LIP_SYNC.vowels)c.vowels[v]=Object.assign({},LIP_SYNC.vowels[v]);
  if(o&&typeof o==='object'){
    for(const k of ['staleMs','gate','span'])if(Number.isFinite(o[k]))c[k]=o[k];
    if(o.vowels&&typeof o.vowels==='object')for(const v in c.vowels){
      const s=o.vowels[v];if(!s||typeof s!=='object')continue;
      if(Number.isFinite(s.form))c.vowels[v].form=s.form;if(Number.isFinite(s.scale))c.vowels[v].scale=s.scale;
    }
  }
  if(!(c.span>0))c.span=LIP_SYNC.span;
  return c;
}

const FRONTISH={'front hair':1,'side hair':1,'ahoge':1};

// ---------- helpers for tools and diagnostics (not in upstream) ----------
function roleOf(part){requireDeps();return Rigger.baseName(String(part.name).replace(/_(l|r)$/,''));}
function detect(rig){
  const layers=(rig&&Array.isArray(rig.layers))?rig.layers:[],an=(rig&&rig.anchors)||{};
  const face=layers.some(p=>roleOf(p)==='face');
  const eyeL=!!an.eyeL,eyeR=!!an.eyeR;
  const mouth=layers.some(p=>!p.synthetic&&(roleOf(p)==='mouth_open'||roleOf(p)==='mouth_close'));
  return {face,eyeL,eyeR,eyes:eyeL&&eyeR,mouth,ok:face&&eyeL&&eyeR&&mouth};
}
const WARNINGS=[
  [/^空のレイヤー "(.*)" をスキップしました$/,m=>'Skipped empty layer "'+m[1]+'".'],
  [/^face レイヤーがありません/,()=>'No face layer: the centre of the canvas is used as the face.'],
  [/^未知のレイヤー名 "(.*)" — (頭|体)に追従させます$/,m=>'Unknown layer name "'+m[1]+'": it follows the '+(m[2]==='頭'?'head':'body')+'.'],
  [/^"(.*)" の左右分離に失敗/,m=>'Could not split "'+m[1]+'" into left and right parts (empty layer?).'],
  [/^目のアンカーが不完全です/,()=>'Eye anchors are incomplete (check the eyewhite and irides layers).'],
  [/^mouth_open \/ mouth_close がありません/,()=>'No mouth_open or mouth_close layer.'],
  [/^不足する閉じ目を自動配置しました/,()=>'Added generic closed eyes for the missing eye_close layers.'],
  [/^mouth_close が無いため汎用閉じ口を自動配置しました/,()=>'No mouth_close layer: added a generic closed mouth.']];
function translateWarning(text){
  const s=String(text);
  for(const [re,fn] of WARNINGS){const m=re.exec(s);if(m)return fn(m);}
  return s;
}
// B8 import: check a settings file before it is stored, without a loaded
// character. Same checks, order and reason codes as core.applySettings(), run
// against the PSD fingerprint alone. Layer records cannot be matched without
// the rig, so they are checked for shape only (RigRuntime.settings with no
// known layer ids). Returns {ok:true, reason:null} or {ok:false, reason, message}.
function checkSettings(value,modelId,opts){
  requireDeps();
  const o=opts&&typeof opts==='object'?opts:{};
  const fail=(reason,message)=>({ok:false,reason,message});
  let v=value;
  if(typeof v==='string'){try{v=JSON.parse(v);}catch(err){return fail('format','Not valid JSON.');}}
  if(!v||typeof v!=='object'||Array.isArray(v)||v.format!==RT.SETTINGS_FORMAT||!(v.version===1||v.version===2))
    return fail('format','Not an Anime2.5DRig settings file (format "'+RT.SETTINGS_FORMAT+'", version 1 or 2).');
  if(!o.anyModel&&v.modelId!==modelId)return fail('model-mismatch','These settings were saved for a different PSD.');
  try{RT.settings(v,modelId,RANGES,[],DEFAULTS,{anyModel:!!o.anyModel});}
  catch(err){return fail('invalid',err&&err.message?err.message:String(err));}
  return {ok:true,reason:null};
}
// RigRuntime.fingerprint() fed in chunks (for example a fetch stream), so the
// PSD never has to be held in memory at once: digest() equals
// RigRuntime.fingerprint(wholeFile). Same arithmetic as upstream runtime.js.
function createFingerprint(){
  let a=2166136261,c=5381,n=0;
  return {
    update(chunk){
      const b=chunk instanceof Uint8Array?chunk:ArrayBuffer.isView(chunk)?new Uint8Array(chunk.buffer,chunk.byteOffset,chunk.byteLength):new Uint8Array(chunk);
      for(let i=0;i<b.length;i++){a=Math.imul(a^b[i],16777619);c=Math.imul(c,33)^b[i];}
      n+=b.length;
      return this;
    },
    digest(){return n.toString(16)+'-'+(a>>>0).toString(16)+'-'+(c>>>0).toString(16);}
  };
}
function finite(v){return typeof v==='number'&&Number.isFinite(v);}
function checkRig(rig){
  const bad=msg=>{throw new Error('CharacterRigCore: invalid rig ('+msg+')');};
  if(!rig||typeof rig!=='object')bad('not an object');
  if(!rig.canvas||!Number.isInteger(rig.canvas.w)||!Number.isInteger(rig.canvas.h)||rig.canvas.w<2||rig.canvas.h<2)bad('canvas');
  if(!Array.isArray(rig.layers)||!rig.layers.length)bad('no layers');
  const a=rig.anchors;
  if(!a||!a.face||!a.mouth||!a.neckPivot||!a.bodyPivot||!finite(a.faceScale)||!finite(a.neckTop)||!finite(a.neckBottom))bad('anchors');
  for(const p of rig.layers){
    if(!p||typeof p.name!=='string'||!Number.isInteger(p.z)||!(p.w>0)||!(p.h>0)||!finite(p.x)||!finite(p.y))bad('layer fields');
    if(!p.img||!p.img.data||p.img.data.length!==p.img.width*p.img.height*4)bad('layer image "'+p.name+'"');
  }
}

function create(rig,options){
requireDeps();
checkRig(rig);
const opts0=options||{};
const random=typeof opts0.random==='function'?opts0.random:Math.random;   // PORT: injectable instead of Math.random
const modelId=typeof opts0.modelId==='string'?opts0.modelId:'';
const lip=lipSyncConfig(opts0.lipSync);

// ---------- model state (rebuilt per PSD) ----------
// PORT: upstream module globals become per-instance closure state.
let currentRig=null,lastFrame=null;
let layers=[],A=null,baseAnchors=null,anchorOffsets={},CW=768,CH=768,FS=1,NP=null,BP=null,FC=null,CHEST=null,hasEyeClose2=false;
const bounce={x:0,v:0,dy:0};
const images=new WeakMap();   // PORT: layer -> rig part image, for the avatar's texture upload

// Port of upstream prepareLayers(): grid mesh, UVs, indices and strand weights per layer.
function buildGeometry(rig){
  const prepared=[],W=rig.canvas.w;
  // PORT: the MAX_TEXTURE_SIZE / MAX_VIEWPORT_DIMS checks and the try/catch that
  // disposed GL objects on failure belong to the avatar (they need a GL context).
  for(const Lr of rig.layers){
    const L=Object.assign({visible:true,opacity:1},Lr,{id:String(Lr.z)+':'+Lr.name});
    delete L.img;
    L.defaultDepth=L.depth;L.defaultOpacity=L.opacity;
    prepared.push(L);
    const cell=(L.phys?30:42)*Math.max(0.6,W/768);
    const {nx,ny}=RT.meshSize(L.w,L.h,cell),nv=(nx+1)*(ny+1);
    const base=new Float32Array(nv*2),uv=new Float32Array(nv*2);
    let k=0;
    for(let j=0;j<=ny;j++)for(let i=0;i<=nx;i++){base[k]=L.x+L.w*i/nx;base[k+1]=L.y+L.h*j/ny;uv[k]=i/nx;uv[k+1]=j/ny;k+=2;}
    const idx=new Uint16Array(nx*ny*6);let q=0;
    for(let j=0;j<ny;j++)for(let i=0;i<nx;i++){const a=j*(nx+1)+i,b=a+1,c=a+nx+1,d=c+1;idx[q++]=a;idx[q++]=b;idx[q++]=c;idx[q++]=b;idx[q++]=d;idx[q++]=c;}
    L.base=base;L.cur=new Float32Array(base);
    L.bn=Rigger.baseName(L.name.replace(/_(l|r)$/,''));
    if(L.strands&&L.strands.length){
      const S=L.strands,nS=S.length;
      let spacing=120;
      if(nS>1){const ds=[];for(let s=1;s<nS;s++)ds.push(S[s].x-S[s-1].x);ds.sort((a,b)=>a-b);spacing=ds[ds.length>>1];}
      const sig=Math.max(1,spacing*0.6);
      L.sw=new Float32Array(nv*nS);L.su=new Float32Array(nv);
      L.spr=S.map((s,i)=>({stiff:{x:0,v:0,dx:0},soft:{x:0,v:0,dx:0},phase:i*1.37+L.z}));
      for(let v=0;v<nv;v++){
        const x=base[v*2],y=base[v*2+1];let tot=0;
        for(let s=0;s<nS;s++){const w=Math.exp(-Math.pow((x-S[s].x)/sig,2));L.sw[v*nS+s]=w;tot+=w;}
        let rY=0,tY=0;
        if(tot>1e-6){for(let s=0;s<nS;s++){L.sw[v*nS+s]/=tot;rY+=L.sw[v*nS+s]*S[s].rootY;tY+=L.sw[v*nS+s]*S[s].tipY;}}
        else{L.sw[v*nS]=1;rY=S[0].rootY;tY=S[0].tipY;}
        L.su[v]=clamp((y-rY)/Math.max(1,tY-rY),0,1);
      }
    }
    // PORT: upstream made an ImageData and a thumbnail here and called
    // renderer.upload(L,{positions:L.cur,uvs:uv,indices:idx,image}). The arrays
    // are kept on the layer instead; see mesh(L).
    L.uv=uv;L.idx=idx;images.set(L,Lr.img);
  }
  return prepared;
}
// Front-hair block weights depend on the face anchor, so they follow anchor edits.
function buildBangWeights(L){
  if(L.bn!=='front hair'||!L.su){L.bw=null;return;}
  const fw=A.face.x1-A.face.x0,fcx=A.face.cx,f=36,b1=fcx-fw*0.22,b2=fcx+fw*0.22,nv=L.base.length/2;
  L.bw=new Float32Array(nv*3);
  for(let v=0;v<nv;v++){const x=L.base[v*2],s1=smooth((x-b1)/f+0.5),s2=smooth((x-b2)/f+0.5);L.bw[v*3]=1-s1;L.bw[v*3+1]=s1*(1-s2);L.bw[v*3+2]=s2;}
}
function applyAnchors(){
  if(!baseAnchors)return;
  const a=JSON.parse(JSON.stringify(baseAnchors)),o=anchorOffsets,off=k=>o[k]||{};
  a.face.cx+=off('face').dx||0;a.face.cy+=off('face').dy||0;
  for(const s of ['L','R']){const e=a['eye'+s];if(!e)continue;e.icx+=off('eye'+s).dx||0;e.icy+=off('eye'+s).dy||0;e.closeY+=off('eye'+s+'Close').dy||0;}
  const m=off('mouth');for(const k of ['cx','x0','x1'])a.mouth[k]+=m.dx||0;for(const k of ['cy','y0','y1'])a.mouth[k]+=m.dy||0;
  a.neckPivot.cx+=off('neck').dx||0;a.neckPivot.cy+=off('neck').dy||0;
  A=a;FS=A.faceScale;NP=A.neckPivot;BP=A.bodyPivot;FC={x:A.face.cx,y:A.face.cy};
  const ch=off('chest'),fh=A.face.y1-A.face.y0;
  CHEST={cx:NP.cx+(ch.dx||0),cy:A.neckBottom+fh*0.60+(ch.dy||0),rx:Math.max(1,(A.face.x1-A.face.x0)*0.60),ry:Math.max(1,fh*0.45)};
  for(const L of layers)buildBangWeights(L);
  // PORT: anchor summary text, SVG overlay and invalidate() removed.
}
function applyRig(rig){
  // PORT: contextLost check, renderer.dispose of the previous layers, canvas and
  // overlay sizing, layer list, diagnostics and button states removed (avatar/UI).
  const prepared=buildGeometry(rig);
  layers=prepared;currentRig=rig;
  CW=rig.canvas.w;CH=rig.canvas.h;
  baseAnchors=JSON.parse(JSON.stringify(rig.anchors));anchorOffsets={};
  applyAnchors();
  Object.assign(bounce,{x:0,v:0,dy:0});lastFrame=null;blinkT=-1;blinkVariant=1;irisBounceT=-1;
  hasEyeClose2=layers.some(L=>L.bn==='eye_close2');
}

// ---------- parameters ----------
const T=Object.assign({},P);
const cur=Object.assign({},P);
const auto=Object.assign({},AUTO_DEFAULTS);
if(opts0.auto&&typeof opts0.auto==='object')for(const k of AUTO_KEYS)if(typeof opts0.auto[k]==='boolean')auto[k]=opts0.auto[k];
const parameterRanges=RANGES;
function setSlider(key,val){
  // PORT: upstream wrote to the slider element (which clamps and snaps) and read it back.
  if(!own(parameterRanges,key))return;
  T[key]=sliderValue(key,val);
}
function setAuto(key,value){
  auto[key]=value;
  // PORT: microphone and camera start/stop, toggle chips and sync removed.
  if(key==='blink'&&!value){blinkT=-1;blinkVariant=1;irisBounceT=-1;}
}
let activePreset=null;
function togglePreset(name){
  if(!presets[name])return;
  if(activePreset===name){activePreset=null;for(const k in presets.neutral)setSlider(k,presets.neutral[k]);}
  else{for(const k in presets[name])setSlider(k,presets[name][k]);activePreset=name;}
  // PORT: highlightPresets, commitHistory and syncState removed.
}
function clearPreset(){if(!activePreset)return;togglePreset(activePreset);}
function resetParams(){
  activePreset=null;
  for(const key in parameterRanges)setSlider(key,DEFAULTS[key]);
  Object.assign(cur,T);
}

// ---------- settings ----------
function defaultLayerOrder(){return layers.slice().sort((a,b)=>a.z-b.z).map(L=>L.id);}
function applySettings(value,opts={}){
  const data=RT.settings(value,modelId,parameterRanges,layers.map(L=>L.id),DEFAULTS,{anyModel:!!opts.anyModel,anchorLimit:Math.max(CW,CH)});
  activePreset=null;
  for(const [key,n] of Object.entries(data.params))setSlider(key,n);
  activePreset=data.preset;   // PORT: highlightPresets() removed
  Object.assign(cur,T);
  // PORT: upstream applies auto toggles unless opts.auto===false. Here only with
  // opts.auto===true: an upstream export carries the editor's defaults
  // (talk on, mouse off), which would undo the companion defaults.
  if(opts.auto===true)for(const [key,n] of Object.entries(data.auto))setAuto(key,n);
  const byId=new Map(layers.map(L=>[L.id,L])),records=new Map(data.layers.map(r=>[r.id,r]));
  layers=RT.mergeLayerOrder(defaultLayerOrder(),data.layers.map(r=>r.id)).map(id=>{
    const L=byId.get(id),r=records.get(id);
    if(r){L.visible=r.visible;L.opacity=r.opacity;L.depth=r.depth;}
    else{L.visible=true;L.opacity=L.defaultOpacity;L.depth=L.defaultDepth;}
    return L;
  });
  anchorOffsets=data.anchors;applyAnchors();
  // PORT: setBackground, renderLayerList and invalidate removed; background is returned.
  return data;
}

// ---------- mouse follow ----------
const mouse={x:0,y:0,in:false};
// PORT: upstream's canvas mousemove/mouseleave handlers; the avatar passes inputs.pointer.
function setPointer(p){
  if(p&&typeof p==='object'&&Number.isFinite(p.x)&&Number.isFinite(p.y)){mouse.x=clamp(p.x,-1.5,1.5);mouse.y=clamp(p.y,-1.5,1.5);mouse.in=true;}
  else mouse.in=false;
}

// ---------- animation ----------
let blinkT=-1,blinkVariant=1,blinkBounceStarted=false,irisBounceT=-1,nextBlink=null;   // PORT: nextBlink is set on the first step (upstream: performance.now()+1800 at load)
const rnd={ax:0,ay:0,az:0,bd:0,ex:0,ey:0};let nextRnd=0;
// PORT: random-talking state (talkOn, talkV, talkTgt, nextTalkState, nextSyl) not ported.
let camPhysScale=1;
let speech=null,time=0;   // PORT: speech stored by setSpeech(); time = last step's now
// PORT: conversation mood (plan B7; not in upstream). See setMood() in the header.
let mood=null,moodHoldMs=0,moodUntil=null;
function setMood(name,holdMs){
  if(name===null||name===undefined||name===''||name==='neutral'){mood=null;moodHoldMs=0;moodUntil=null;return mood;}
  if(typeof name!=='string'||!own(presets,name))return mood;
  mood=name;moodHoldMs=Number.isFinite(holdMs)&&holdMs>0?holdMs:0;moodUntil=null;   // moodUntil is set by the next step
  return mood;
}

function fadeAlpha(L,e,alt){
  if(!L.fade)return 1;
  if(L.fade==='eyeOpen'){const v=L.side==='L'?e.eyeOpenL:e.eyeOpenR;return smooth((v-(0.10+e.eyeEase*0.45))/0.15);}
  if(L.fade==='eyeClose'||L.fade==='eyeClose2'){
    const alternate=blinkVariant===2&&alt[L.side];
    if((L.fade==='eyeClose2')!==alternate)return 0;
    const v=L.side==='L'?e.eyeOpenL:e.eyeOpenR;return 1-smooth((v-(0.10+e.eyeEase*0.45))/0.15);
  }
  if(L.fade==='mouthOpen')return smooth((e.mouthOpen-(0.05+e.mouthEase*0.35))/0.12);
  if(L.fade==='mouthClose')return 1-smooth((e.mouthOpen-(0.05+e.mouthEase*0.35))/0.12);
  return 1;
}
function deform(L,e){
  const b=L.base,o=L.cur,n=b.length;
  const isHead=L.group==='head';
  const az=e.angleZ*0.07,cz=Math.cos(az),sz=Math.sin(az);
  const ab=e.body*0.028,cb=Math.cos(ab),sb=Math.sin(ab);
  const bn=L.bn,eyeSide=L.side,EA=eyeSide==='L'?A.eyeL:(eyeSide==='R'?A.eyeR:null);
  const vOpen=eyeSide==='L'?e.eyeOpenL:e.eyeOpenR;
  const mo=e.mouthOpen,mHalfW=(A.mouth.x1-A.mouth.x0)/2;
  const nS=L.strands?L.strands.length:0;
  const bcx=L.x+L.w/2,bcy=L.y+L.h/2;
  const kind=L.phys==='sway'?'acc':FRONTISH[bn]?'fh':'bh';
  const physOn=nS&&auto.phys&&L.su;
  const ampK=kind==='acc'?e.accAmp*1.4:kind==='fh'?e.fhAmp:e.physAmp;
  const softK=kind==='acc'?0.8:kind==='fh'?e.fhSoft:e.soft;
  const powA=kind==='acc'?1.2:kind==='fh'?1.8:2.1;
  for(let k=0;k<n;k+=2){
    let x=b[k],y=b[k+1];
    const vi=k>>1;
    // --- closed-eye / mouth scale ---
    if(EA&&(bn==='eye_close'||bn==='eye_close2')){
      const sE=eyeSide==='L'?e.eyeScaleL:e.eyeScaleR;
      if(sE!==1){const cxE=(EA.x0+EA.x1)/2,cyE=(EA.y0+EA.y1)/2;x=cxE+(x-cxE)*sE;y=cyE+(y-cyE)*sE;}
    }
    if(bn==='mouth_open'||bn==='mouth_close'){
      const sM=e.mouthScale;
      if(sM!==1){x=A.mouth.cx+(x-A.mouth.cx)*sM;y=A.mouth.cy+(y-A.mouth.cy)*sM;}
    }
    // --- local features ---
    if(L.fade==='eyeOpen'&&EA){
      if(bn==='irides'){
        const isc=e.irisScale,ibx=e.irisBounceX||1,iby=e.irisBounceY||1;
        x=EA.icx+(x-EA.icx)*isc*ibx;y=EA.icy+(y-EA.icy)*isc*iby;
        x+=e.eyeX*11*FS;y+=e.eyeY*6*FS;
        const tl=smooth((0.32-vOpen)/0.32);   // iris stays round until nearly closed
        y=EA.closeY+(y-EA.closeY)*(1-0.80*tl);
      }else{
        y=EA.closeY+(y-EA.closeY)*(1-0.85*(1-vOpen));   // lid compression
      }
    }
    if((L.fade==='eyeClose'||L.fade==='eyeClose2')&&EA){
      y-=vOpen*3;y+=e.eyeCY*14*FS;
      const thE=e.eyeCAng*0.3*(eyeSide==='L'?1:-1);
      if(thE){const ct=Math.cos(thE),st=Math.sin(thE),rx=x-bcx,ry=y-bcy;x=bcx+rx*ct-ry*st;y=bcy+rx*st+ry*ct;}
    }
    if(bn==='eyebrow'){
      y+=(-e.brow*9+(1-vOpen)*3.5)*FS;
      const th=(eyeSide==='L'?(e.browAngL+e.browAngSym):(e.browAngR-e.browAngSym))*0.30;
      if(th){const ct=Math.cos(th),st=Math.sin(th),rx=x-bcx,ry=y-bcy;x=bcx+rx*ct-ry*st;y=bcy+rx*st+ry*ct;}
    }
    if(L.fade==='mouthOpen'){
      y=A.mouth.y0+(y-A.mouth.y0)*(0.5+0.5*mo);
      const q=Math.pow(Math.abs(x-A.mouth.cx)/(mHalfW+4),1.5);
      y-=e.mouthForm*6*FS*(q-0.35);
    }
    if(L.fade==='mouthClose'){
      y+=e.mouthCY*14*FS;
      const thM=e.mouthCAng*0.35;
      if(thM){const ct=Math.cos(thM),st=Math.sin(thM),rx=x-A.mouth.cx,ry=y-A.mouth.cy;x=A.mouth.cx+rx*ct-ry*st;y=A.mouth.cy+rx*st+ry*ct;}
    }
    if(bn==='face'&&y>A.mouth.cy)y+=mo*6*FS*smooth((y-A.mouth.cy)/Math.max(1,A.face.y1-A.mouth.cy));
    // --- head transform ---
    let hw=isHead?1:(L.group==='body'?0.16:0);   // body subtly follows head XYZ
    if(bn==='neck')hw=0.55*smooth((A.neckBottom-y)/Math.max(1,A.neckBottom-A.neckTop));
    if(hw>0){
      const rx=x-NP.cx,ry=y-NP.cy,rx2=rx*cz-ry*sz,ry2=rx*sz+ry*cz;
      x+=(rx2-rx)*hw;y+=(ry2-ry)*hw;
      const dd=L.depth;
      x+=hw*FS*(e.angleX*(14+40*(dd-1))+e.angleX*(NP.cy-y)*0.028);
      y+=hw*FS*(-e.angleY*(9+30*(dd-1))-e.angleY*(dd-1)*(y-FC.y)*0.05);
    }
    // --- breathing ---
    y-=(L.group==='body'?e.breath*2.0:e.breathHead*1.6)*FS;
    if(bn==='topwear'&&y<CHEST.cy)y-=e.breath*2.2*FS*smooth((CHEST.cy-y)/(CHEST.ry*2));   // shoulders rise
    if(bn==='topwear')x=NP.cx+(x-NP.cx)*(1+e.breath*0.003);
    // --- bust jiggle ---
    if(bn==='topwear'){
      const gx=(x-CHEST.cx)/CHEST.rx,gy=(y-(CHEST.cy+e.bustY*70*FS))/CHEST.ry;
      y+=bounce.dy*e.bust*Math.exp(-gx*gx-gy*gy);
    }
    // --- arms ---
    if(bn==='handwear'){
      const w=smooth((y-L.y)/L.h*1.15);
      y-=e.armY*30*FS*w;y+=e.armPos*40*FS;x+=e.armY*6*FS*w*(x<NP.cx?1:-1);
    }
    // --- bang blocks ---
    if(L.bw){const m=Math.pow(L.su[vi],1.4)*22*FS;x+=(e.bangL*L.bw[vi*3]+e.bangC*L.bw[vi*3+1]+e.bangR*L.bw[vi*3+2])*m;}
    // --- strand physics: stiff root, fluffy tips (front hair / accessories have their own params) ---
    if(physOn){
      const u=kind==='fh'?Math.min(1,L.su[vi]*1.6):L.su[vi];
      const amp=Math.pow(u,powA)*ampK,softMix=Math.min(1,Math.pow(u,1.2)*softK);
      let dx=0;
      for(let s=0;s<nS;s++){const w=L.sw[vi*nS+s];if(w<0.001)continue;const sp=L.spr[s];dx+=w*(sp.stiff.dx*(1-softMix)+sp.soft.dx*softMix);}
      x+=dx*amp;y+=Math.abs(dx)*amp*0.12;
    }
    o[k]=x;o[k+1]=y;
  }
  // --- body rotation (around bottom center) ---
  if(Math.abs(ab)>1e-4){
    for(let k=0;k<n;k+=2){const rx=o[k]-BP.cx,ry=o[k+1]-BP.cy;o[k]=BP.cx+rx*cb-ry*sb;o[k+1]=BP.cy+rx*sb+ry*cb;}
  }
}
function updateSprings(e,t,dt,wind){
  const headDX=(e.angleX*14+e.angleZ*0.07*(NP.cy-FC.y))*FS;
  const bodyDX=e.body*0.028*(BP.cy-NP.cy)*0.35+e.angleX*14*0.16*FS;
  for(const L of layers){
    if(!L.spr)continue;
    const base=L.group==='head'?headDX:bodyDX,windScale=L.phys==='sway'&&L.group!=='head'?2.5:1;
    for(const sp of L.spr){
      const w=wind?(1.8*Math.sin(t*0.8+sp.phase)+1.0*Math.sin(t*1.9+sp.phase*2.3))*windScale:0;
      const txv=base+w*FS;
      RT.spring(sp.stiff,txv,70,9,dt);sp.stiff.dx=-(sp.stiff.x-txv)*2.2;
      RT.spring(sp.soft,txv,16,1.3,dt);sp.soft.dx=-(sp.soft.x-txv)*3.0;
    }
  }
  const bustTgt=(e.breath*3.0-e.angleY*6.0+e.body*4.0)*FS;
  RT.spring(bounce,bustTgt,140,4.2,dt);bounce.dy=-(bounce.x-bustTgt)*3.0;
}
// PORT: speech input from the voice pipeline (plan B5 "Lip sync inside step()").
// Returns the mouth opening 0..1 and the vowel; the level is held until it is
// stale. A stamp too far in the FUTURE also counts as stale, so a speech stamp
// from another clock cannot hold the mouth open for ever.
function speechInput(now,s){
  if(!s||typeof s!=='object')return {open:0,vowel:null};
  let level=Number(s.level);const at=Number(s.at);
  if(!Number.isFinite(level)||!Number.isFinite(at)||Math.abs(now-at)>lip.staleMs)level=0;
  const vowel=typeof s.vowel==='string'?s.vowel.toLowerCase():null;
  return {open:clamp((level-lip.gate)/lip.span,0,1),vowel};
}
function animate(now,dt,inputs){
  // PORT: anchor mode (restPose) removed.
  const t=now/1000;
  const tgt=Object.assign({},T);
  // PORT: mood overlay (setMood; not in upstream). The preset's offsets from
  // 'neutral' are added to the targets, except mouthOpen (lip sync owns the
  // mouth). It does not set activePreset, so blinking continues below. An
  // explicit preset wins.
  if(mood&&!activePreset){const m=presets[mood],n=presets.neutral;for(const k in m)if(k!=='mouthOpen')tgt[k]=clamp(tgt[k]+m[k]-n[k],...parameterRanges[k]);}
  const camLive=false;   // PORT: camera tracking and OBS removed; kept as a constant so the lines below stay verbatim
  if(!camLive&&auto.mouse&&mouse.in){tgt.angleX=clamp(mouse.x*0.9,-1,1);tgt.angleY=clamp(-mouse.y*0.7,-1,1);tgt.eyeX=clamp(mouse.x*1.2,-1,1);tgt.eyeY=clamp(-mouse.y*0.8,-1,1);}
  if(auto.idle&&!camLive){
    tgt.angleX+=0.13*Math.sin(t*0.42)+0.05*Math.sin(t*1.13);
    tgt.angleY+=0.08*Math.sin(t*0.31+1.7);
    tgt.angleZ+=0.07*Math.sin(t*0.23+0.5);
    tgt.body+=0.10*Math.sin(t*0.19+2.1);
  }
  if(auto.rand&&!camLive){
    if(now>nextRnd){nextRnd=now+1400+random()*2600;
      rnd.ax=(random()*2-1)*0.55;rnd.ay=(random()*2-1)*0.40;rnd.az=(random()*2-1)*0.35;
      rnd.bd=(random()*2-1)*0.30;rnd.ex=(random()*2-1)*0.60;rnd.ey=(random()*2-1)*0.35;}
    tgt.angleX=clamp(tgt.angleX+rnd.ax,-1,1);tgt.angleY=clamp(tgt.angleY+rnd.ay,-1,1);
    tgt.angleZ=clamp(tgt.angleZ+rnd.az,-1,1);tgt.body=clamp(tgt.body+rnd.bd,-1,1);
    tgt.eyeX=clamp(tgt.eyeX+rnd.ex,-1,1);tgt.eyeY=clamp(tgt.eyeY+rnd.ey,-1,1);
  }
  // PORT: random talking (auto.talk) removed; it would fight real lip sync.
  if(auto.blink&&!camLive&&!activePreset){
    if(blinkT<0&&now>nextBlink){blinkT=0;blinkBounceStarted=false;blinkVariant=hasEyeClose2&&random()<0.2?2:1;nextBlink=now+1600+random()*3800;if(random()<0.18)nextBlink=now+280;}
    if(blinkT>=0){blinkT+=dt;
      const d=blinkT,hold=blinkVariant===2?3.4:0.34;let v;
      if(d<0.08)v=1-d/0.08;else if(d<0.08+hold)v=0;else if(d<0.24+hold){
        v=(d-0.08-hold)/0.16;
        if(!blinkBounceStarted&&v>0.12){blinkBounceStarted=true;irisBounceT=0;}
      }else{v=1;blinkT=-1;}
      tgt.eyeOpenL=Math.min(tgt.eyeOpenL,v);tgt.eyeOpenR=Math.min(tgt.eyeOpenR,v);
    }
  }
  if(irisBounceT>=0){irisBounceT+=dt;if(irisBounceT>0.52)irisBounceT=-1;}
  // PORT: upstream's microphone and OBS-relay mouth lines are replaced by speech
  // from the voice pipeline. Same form: mouthOpen = max(target, level).
  const sp=speechInput(now,inputs.speech===undefined?speech:inputs.speech);
  if(sp.open>0){
    tgt.mouthOpen=Math.max(tgt.mouthOpen,sp.open);
    const shape=sp.vowel&&own(lip.vowels,sp.vowel)?lip.vowels[sp.vowel]:null;
    if(shape){tgt.mouthForm+=shape.form;tgt.mouthScale*=shape.scale;}
  }
  const kSmooth=1-Math.exp(-dt*14);
  for(const k in cur){tgt[k]=RT.clamp(tgt[k],...parameterRanges[k]);cur[k]+=(tgt[k]-cur[k])*kSmooth;}
  const e=Object.assign({},cur);
  e.irisBounceX=1;e.irisBounceY=1;
  if(irisBounceT>=0){
    const p=irisBounceT/0.52,damp=Math.exp(-2.2*p);
    const scale=1+0.18*Math.sin(p*Math.PI*4.0)*damp,squash=0.10*Math.sin(p*Math.PI*4.0+Math.PI/2)*damp;
    e.irisBounceX=scale*(1+squash);e.irisBounceY=scale*(1-squash);
  }
  camPhysScale+=((camLive?0.5:1)-camPhysScale)*Math.min(1,dt*4);   // calmer hair while tracking
  e.physAmp*=camPhysScale;e.soft*=camPhysScale;e.fhAmp*=camPhysScale;e.fhSoft*=camPhysScale;
  e.breath=0.5+0.5*Math.sin(t*2*Math.PI/3.4);
  e.breathHead=0.5+0.5*Math.sin(t*2*Math.PI/3.4-0.6);   // head follows chest with a lag
  updateSprings(e,t,dt,auto.idle);
  return e;
}

// ---------- render (without GL) ----------
function render(e){
  const alt={L:false,R:false};
  for(const L of layers)if(L.fade==='eyeClose2'&&L.side&&L.visible&&L.opacity>0)alt[L.side]=true;
  const items=[],masks=[],updated=[];
  for(const L of layers){
    const isMask=L.bn==='eyewhite'&&!!L.side;
    const alpha=L.visible?fadeAlpha(L,e,alt)*L.opacity:0;
    if(alpha<0.004&&!isMask)continue;
    deform(L,e);updated.push(L);   // PORT: upstream called renderer.positions(L,L.cur) here
    if(isMask)masks.push({L,side:L.side});
    if(alpha>=0.004)items.push({L,alpha,clip:L.bn==='irides'&&L.side?L.side:null});
  }
  // PORT: returned instead of drawn. Upstream's background in normal (non-export)
  // rendering is transparent; the mask-failure retry is the avatar's job.
  return {width:CW,height:CH,background:[0,0,0,0],masks,items,updated};
}
// PORT: pose for frame() before the first step(): the smoothed parameters, still.
function stillPose(){return Object.assign({},cur,{irisBounceX:1,irisBounceY:1,breath:0,breathHead:0});}

applyRig(rig);
resetParams();

// ---------- public API ----------
const settingsFailure=(reason,message)=>({ok:false,reason,message});
return {
  step(now,dt,inputs){
    // PORT: upstream tick() clamps dt to [0, 0.05] before animate().
    dt=Number.isFinite(dt)?Math.max(0,Math.min(0.05,dt)):0;
    if(!Number.isFinite(now))now=time+dt*1000;
    const inp=inputs&&typeof inputs==='object'?inputs:{};
    setPointer(inp.pointer);
    if(nextBlink===null){
      nextBlink=now+1800;
      if(speech)speech.at=now;   // PORT: speech set before the first step counts from it
    }else if(now<time){
      // PORT: the clock went backwards (upstream's never does). Shift every
      // absolute timer by the same amount so blinks, glances, the mood hold and
      // the held speech level carry on instead of stalling until it catches up.
      const back=time-now;
      nextBlink-=back;nextRnd-=back;
      if(moodUntil!==null)moodUntil-=back;
      if(speech)speech.at-=back;
    }
    time=now;
    if(mood&&moodHoldMs>0){if(moodUntil===null)moodUntil=now+moodHoldMs;else if(now>=moodUntil)setMood(null);}
    lastFrame=animate(now,dt,inp);
    return lastFrame;
  },
  frame(e){return render(e||lastFrame||stillPose());},
  setSpeech(level,vowel){speech={level:Number(level),vowel:typeof vowel==='string'?vowel:null,at:time};},
  setMood(name,opts){return setMood(name,opts&&typeof opts==='object'?Number(opts.holdMs):0);},
  setPreset(name){
    if(name===null||name===undefined||name==='')clearPreset();
    else if(own(presets,name)&&activePreset!==name)togglePreset(name);
    return activePreset;
  },
  togglePreset(name){if(own(presets,name))togglePreset(name);return activePreset;},
  setParam(key,value){
    if(!own(parameterRanges,key)||typeof value!=='number'||!Number.isFinite(value))return false;
    setSlider(key,value);
    if(activePreset)activePreset=null;   // upstream slider handler: editing a parameter clears the preset
    return true;
  },
  setAuto(key,value){
    if(!AUTO_KEYS.includes(key)||typeof value!=='boolean')return false;
    setAuto(key,value);return true;
  },
  resetParams(){resetParams();},
  setAnchorOffsets(offsets){
    anchorOffsets=RT.anchors(offsets,Math.max(CW,CH));applyAnchors();
    return JSON.parse(JSON.stringify(anchorOffsets));
  },
  applySettings(value,opts){
    const o=opts&&typeof opts==='object'?opts:{};
    let v=value;
    if(typeof v==='string'){try{v=JSON.parse(v);}catch(err){return settingsFailure('format','Not valid JSON.');}}
    // Same checks, in the same order, as the start of RigRuntime.settings, so the
    // caller gets a stable reason code instead of upstream's Japanese message.
    if(!v||typeof v!=='object'||Array.isArray(v)||v.format!==RT.SETTINGS_FORMAT||!(v.version===1||v.version===2))
      return settingsFailure('format','Not an Anime2.5DRig settings file (format "'+RT.SETTINGS_FORMAT+'", version 1 or 2).');
    if(!o.anyModel&&v.modelId!==modelId)return settingsFailure('model-mismatch','These settings were saved for a different PSD.');
    try{
      const data=applySettings(v,{anyModel:!!o.anyModel,auto:o.auto===true});
      return {ok:true,reason:null,missingLayers:data.missingLayers,unknownLayers:data.unknownLayers,preset:data.preset,background:data.background};
    }catch(err){return settingsFailure('invalid',err&&err.message?err.message:String(err));}
  },
  mesh(L){return {positions:L.cur,uvs:L.uv,indices:L.idx,img:images.get(L)||null};},
  get layers(){return layers;},
  get canvas(){return {w:CW,h:CH};},
  get anchors(){return A;},
  get baseAnchors(){return baseAnchors;},
  get anchorOffsets(){return JSON.parse(JSON.stringify(anchorOffsets));},
  get params(){return Object.assign({},T);},
  get current(){return Object.assign({},cur);},
  get auto(){return Object.assign({},auto);},
  get activePreset(){return activePreset;},
  get activeMood(){return mood;},
  get lastFrame(){return lastFrame;},
  get time(){return time;},
  get modelId(){return modelId;},
  get rig(){return currentRig;},
  get hasEyeClose2(){return hasEyeClose2;}
};
}

const deepFreeze=o=>{for(const k of Object.keys(o))if(o[k]&&typeof o[k]==='object')deepFreeze(o[k]);return Object.freeze(o);};
return {
  create,
  PARAMS:Object.freeze(Object.assign({},P)),
  DEFAULTS:Object.freeze(Object.assign({},DEFAULTS)),
  RANGES:deepFreeze(JSON.parse(JSON.stringify(RANGES))),
  PRESETS:deepFreeze(JSON.parse(JSON.stringify(presets))),
  PRESET_ORDER:Object.freeze(PRESET_ORDER.slice()),
  AUTO_DEFAULTS:Object.freeze(Object.assign({},AUTO_DEFAULTS)),
  LIP_SYNC:deepFreeze(JSON.parse(JSON.stringify(LIP_SYNC))),
  SOURCE,
  roleOf,detect,translateWarning,checkSettings,createFingerprint
};
});
