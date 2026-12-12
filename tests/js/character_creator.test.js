'use strict';
// Tests for static/js/character-creator.js: the B8 tuning import (checked before
// it is stored) and "Remove tuning", the "My characters" rows under polling
// (delete confirmation and focus survive), and the candidate job surviving a
// reload. Runs against a small DOM stand-in (helpers/dom.js) and a mocked fetch.
// Run: node --test tests/js/   (all JS tests), or
//      node --test tests/js/character_creator.test.js
const { test } = require('node:test');
const assert = require('node:assert/strict');

const Core = require('../../static/js/character-rig-core.js');
const { createDocument, build, createStorage } = require('./helpers/dom.js');
const { syntheticRig } = require('./helpers/synthetic.js');
const { CharacterCreator } = require('../../static/js/character-creator.js');

const built = syntheticRig();                 // 512 x 512 See-Through-style PSD
const PSD = new Uint8Array(built.bytes);
const ID = 'a'.repeat(32);
const ID2 = 'b'.repeat(32);
const PSD_URL = `/character-files/${ID}/layers.psd`;
const tick = () => new Promise(r => setImmediate(r));
async function settle(n) { for (let i = 0; i < (n || 10); i++) await tick(); }

function record(id, extra) {
  return Object.assign({
    id, name: 'Kira', status: 'ready', status_detail: null, error: null,
    files: { source: 'source.png', psd: 'layers.psd', rig_settings: null }, rig: { merge_neck: false }
  }, extra);
}
function settingsFor(modelId, extra) {
  return Object.assign({
    format: 'anime25d-settings', version: 2, modelId, params: { mouthForm: 0.4 },
    layers: [{ id: '0:face', visible: true, opacity: 1, depth: 1 }], anchors: { mouth: { dy: 3 } }
  }, extra);
}

/** Install document, window, fetch and sessionStorage; routes: 'METHOD url' -> {status, body} | fn. */
function installEnv(opts) {
  const o = Object.assign({ routes: {}, storage: createStorage() }, opts);
  const doc = createDocument();
  doc.body.appendChild(build(doc, ['div', { id: 'character-modal', class: 'hidden' },
    ['section', { id: 'cc-step-describe' }], ['section', { id: 'cc-step-choose', class: 'hidden' }],
    ['section', { id: 'cc-step-wait', class: 'hidden' }], ['textarea', { id: 'cc-description' }],
    ['div', { id: 'cc-candidates' }], ['input', { id: 'cc-name' }], ['button', { id: 'cc-create-btn' }],
    ['p', { id: 'cc-list-error', class: 'hidden' }], ['p', { id: 'cc-list-empty' }], ['ul', { id: 'cc-list' }],
    ['input', { id: 'cc-tuning-input', type: 'file' }]]));
  const winListeners = [];
  const win = {
    CharacterRigCore: Core,
    addEventListener: (type, fn) => { winListeners.push([type, fn]); },
    removeEventListener: (type, fn) => {
      const i = winListeners.findIndex(([t, f]) => t === type && f === fn);
      if (i >= 0) winListeners.splice(i, 1);
    }
  };
  const requests = [];
  const routes = o.routes;
  const fetchMock = async (url, init) => {
    const method = (init && init.method) || 'GET';
    requests.push({ method, url, body: init && typeof init.body === 'string' ? JSON.parse(init.body) : undefined });
    let r = routes[method + ' ' + url];
    if (typeof r === 'function') r = await r(init);
    if (!r) return new Response(JSON.stringify({ detail: 'That character no longer exists.' }), { status: 404 });
    const body = r.body === undefined ? null : r.body instanceof Uint8Array ? r.body : JSON.stringify(r.body);
    return new Response(body, { status: r.status || 200 });
  };
  const saved = {};
  const set = (k, v) => {
    saved[k] = Object.getOwnPropertyDescriptor(globalThis, k);
    Object.defineProperty(globalThis, k, { value: v, configurable: true, writable: true });
  };
  set('document', doc);
  set('window', win);
  set('fetch', fetchMock);
  set('sessionStorage', o.storage);
  return {
    doc, win, winListeners, requests, routes, storage: o.storage, creators: [],
    list: () => doc.getElementById('cc-list'),
    row: id => doc.getElementById('cc-list').querySelector(`li[data-id="${id}"]`),
    control: (id, action) => doc.getElementById('cc-list').querySelector(`li[data-id="${id}"] [data-action="${action}"]`),
    restore() {
      for (const [k, d] of Object.entries(saved)) {
        if (d) Object.defineProperty(globalThis, k, d);
        else delete globalThis[k];
      }
    }
  };
}

function makeCreator(env, extra) {
  const calls = { notices: [], imported: [], removed: [], deleted: [] };
  const creator = new CharacterCreator(Object.assign({
    notify: (message, options) => calls.notices.push({ kind: (options && options.kind) || 'info', message }),
    onTuningImported: (id, settings) => { calls.imported.push([id, settings]); },
    onTuningRemoved: id => { calls.removed.push(id); },
    onCharacterDeleted: id => { calls.deleted.push(id); }
  }, extra));
  env.creators.push(creator);
  return { creator, calls };
}

function dispose(creator) {
  for (const id of Array.from(creator.polls.keys())) creator.unwatch(id);
  for (const timer of creator.deleteArmed.values()) clearTimeout(timer);
  creator.deleteArmed.clear();
  clearInterval(creator.generateTimer);
  creator._stopElapsedTimer();
}

async function withEnv(opts, fn) {
  const env = installEnv(opts);
  const origWarn = console.warn, origError = console.error, origLog = console.log;
  const logged = { warn: [], error: [] };
  console.warn = (...a) => logged.warn.push(a.map(String).join(' '));
  console.error = (...a) => logged.error.push(a.map(String).join(' '));
  console.log = () => {};
  try {
    await fn(env, logged);
  } finally {
    for (const creator of env.creators) dispose(creator);   // also after a failed assertion
    console.warn = origWarn; console.error = origError; console.log = origLog;
    env.restore();
  }
}

function listRoutes(records) {
  const routes = { 'GET /characters': { body: records.map(r => ({ id: r.id, name: r.name, status: r.status })) } };
  for (const r of records) routes['GET /characters/' + r.id] = () => ({ body: r });
  return routes;
}

/** Choose a file in the hidden file input for character `id` and wait for the import to finish. */
async function importText(env, creator, id, text) {
  creator._startImport(id);
  env.doc.getElementById('cc-tuning-input').files = [{ size: Buffer.byteLength(text), text: async () => text }];
  await creator._onTuningFile();
}
const puts = env => env.requests.filter(r => r.method === 'PUT');
const psdFetches = env => env.requests.filter(r => r.url === PSD_URL);

// ---------------------------------------------------------------------------
// B8 import (K1 / FRONT-5)
// ---------------------------------------------------------------------------

test('B8 import: a file for another PSD or not a settings export is refused before anything is stored', async () => {
  const rec = record(ID);
  const routes = Object.assign(listRoutes([rec]), {
    ['GET ' + PSD_URL]: { body: PSD },
    [`PUT /characters/${ID}/rig-settings`]: { status: 204 }
  });
  await withEnv({ routes }, async (env, logged) => {
    const { creator, calls } = makeCreator(env);
    await creator.refreshList();
    assert.equal(env.control(ID, 'untune'), null, 'no "Remove tuning" without stored tuning');

    // Not a settings export (any JSON object used to be stored): refused, no PSD download needed.
    await importText(env, creator, ID, JSON.stringify({ name: 'not-settings', version: '1.0.0' }));
    assert.equal(puts(env).length, 0);
    assert.equal(psdFetches(env).length, 0);
    assert.match(calls.notices.pop().message, /not an Anime2\.5DRig settings export, so it was not imported/);

    // Settings for another PSD: the fingerprint of layers.psd decides; refused.
    await importText(env, creator, ID, JSON.stringify(settingsFor('ffff-0-0')));
    assert.equal(psdFetches(env).length, 1, 'the PSD was fetched to compute its fingerprint');
    assert.equal(puts(env).length, 0);
    const mismatch = calls.notices.pop();
    assert.equal(mismatch.kind, 'error');
    assert.equal(mismatch.message, 'These tuning settings belong to a different PSD, so they were not imported.');

    // Right PSD, bad values: refused.
    await importText(env, creator, ID, JSON.stringify(settingsFor(built.id, { params: { mouthForm: 'wide' } })));
    assert.equal(puts(env).length, 0);
    assert.match(calls.notices.pop().message, /not valid, so they were not imported/);
    // Not JSON at all.
    await importText(env, creator, ID, '{oops');
    assert.equal(puts(env).length, 0);
    assert.match(calls.notices.pop().message, /not valid JSON/);
    assert.deepEqual(calls.imported, []);
    assert.equal(env.control(ID, 'untune'), null);

    // The right file: stored, then handed to the app; the row offers "Remove tuning".
    const good = settingsFor(built.id);
    await importText(env, creator, ID, JSON.stringify(good));
    assert.equal(puts(env).length, 1);
    assert.equal(puts(env)[0].url, `/characters/${ID}/rig-settings`);
    assert.deepEqual(puts(env)[0].body, good);
    assert.deepEqual(calls.imported, [[ID, good]]);
    assert.deepEqual(calls.notices, [], 'the app shows the success notice (onTuningImported)');
    assert.ok(env.control(ID, 'untune'), '"Remove tuning" is shown');
    assert.equal(env.row(ID).querySelector('.cc-item-detail').textContent, 'Custom tuning imported.');
    const importBtn = env.control(ID, 'import');
    assert.equal(importBtn.disabled, false);
    assert.equal(importBtn.textContent, 'Import tuning…');
    assert.equal(env.doc.getElementById('cc-tuning-input').value, '');
    assert.match(logged.warn.join('\n'), /Tuning file refused \(model-mismatch\)/);
  });
});

test('B8 import: the on-screen character is checked without a download; an unreadable PSD refuses the import', async () => {
  const rec = record(ID);
  const routes = Object.assign(listRoutes([rec]), { [`PUT /characters/${ID}/rig-settings`]: { status: 204 } });
  await withEnv({ routes }, async env => {
    const asked = [];
    const { creator, calls } = makeCreator(env, { activeModelId: id => { asked.push(id); return id === ID ? built.id : null; } });
    await creator.refreshList();
    await importText(env, creator, ID, JSON.stringify(settingsFor('ffff-0-0')));
    assert.deepEqual(asked, [ID]);
    assert.equal(psdFetches(env).length, 0, 'core.modelId of the shown character is used');
    assert.equal(calls.notices.pop().message, 'These tuning settings belong to a different PSD, so they were not imported.');
    await importText(env, creator, ID, JSON.stringify(settingsFor(built.id)));
    assert.equal(puts(env).length, 1);
    assert.equal(calls.imported.length, 1);
  });
  // Not on screen and layers.psd is missing (404): nothing is stored.
  await withEnv({ routes: Object.assign(listRoutes([rec]), { [`PUT /characters/${ID}/rig-settings`]: { status: 204 } }) }, async env => {
    const { creator, calls } = makeCreator(env);
    await creator.refreshList();
    await importText(env, creator, ID, JSON.stringify(settingsFor(built.id)));
    assert.equal(puts(env).length, 0);
    assert.match(calls.notices.pop().message, /could not be checked: this character’s layered image was not found/);
    assert.deepEqual(calls.imported, []);
  });
});

test('"Remove tuning" deletes the stored file through DELETE /characters/{id}/rig-settings', async () => {
  const rec = record(ID, { files: { source: 'source.png', psd: 'layers.psd', rig_settings: 'rig-settings.json' } });
  let fail = true;
  const routes = Object.assign(listRoutes([rec]), {
    [`DELETE /characters/${ID}/rig-settings`]: () => (fail ? { status: 500, body: { detail: 'Disk error.' } } : { status: 204 })
  });
  await withEnv({ routes }, async env => {
    const { creator, calls } = makeCreator(env);
    await creator.refreshList();
    const button = env.control(ID, 'untune');
    assert.ok(button);
    assert.equal(button.textContent, 'Remove tuning');
    // A failure keeps the button and the stored state.
    button.click();
    assert.equal(button.disabled, true);
    assert.equal(button.textContent, 'Removing…');
    await settle();
    assert.equal(calls.notices.pop().message, 'The tuning could not be removed: Disk error.');
    assert.equal(env.control(ID, 'untune').disabled, false);
    assert.deepEqual(calls.removed, []);
    // Success: the row loses the button and the "Custom tuning imported." line.
    fail = false;
    env.control(ID, 'untune').click();
    await settle();
    const deletes = env.requests.filter(r => r.method === 'DELETE');
    assert.deepEqual(deletes.map(r => r.url), [`/characters/${ID}/rig-settings`, `/characters/${ID}/rig-settings`]);
    assert.equal(env.control(ID, 'untune'), null);
    assert.equal(env.row(ID).querySelector('.cc-item-detail').textContent, '');
    assert.equal(creator.records.get(ID).files.rig_settings, null);
    assert.deepEqual(calls.removed, [ID]);
    assert.match(calls.notices.pop().message, /^Removed the imported tuning of “Kira”\.$/);
  });
});

// ---------------------------------------------------------------------------
// Rows under polling (FRONT-4)
// ---------------------------------------------------------------------------

test('polling updates a row in place: the delete confirmation and the focus survive', async () => {
  const working = record(ID, { status: 'queued', files: { source: 'source.png' } });
  const other = record(ID2, { name: 'Other' });
  const routes = Object.assign(listRoutes([working, other]), { [`DELETE /characters/${ID}`]: { status: 204 } });
  await withEnv({ routes }, async env => {
    const { creator, calls } = makeCreator(env);
    await creator.refreshList();
    const row = env.row(ID);
    const del = env.control(ID, 'delete');
    del.click();
    del.focus();
    assert.equal(del.textContent, 'Click again to delete');

    // Polls with the same buttons (queued -> decomposing, new detail text) keep the row.
    creator._onRecord(Object.assign({}, working, { status: 'decomposing', status_detail: 'Separating layers (step 2)' }));
    assert.equal(env.row(ID), row, 'the row element is kept');
    assert.equal(row.querySelector('.cc-badge').textContent, 'Separating layers');
    assert.equal(row.querySelector('.cc-item-detail').textContent, 'Separating layers (step 2)');
    assert.equal(env.control(ID, 'delete'), del);
    assert.equal(del.textContent, 'Click again to delete');
    assert.equal(env.doc.activeElement, del, 'the focus stays');

    // A list refresh keeps unchanged rows attached too.
    await creator.refreshList();
    assert.equal(env.row(ID2), env.list().children[1]);
    routes['GET /characters/' + ID] = () => ({ body: Object.assign({}, working, { status: 'decomposing' }) });
    const otherRow = env.row(ID2);
    await creator.refreshList();
    assert.equal(env.row(ID2), otherRow);
    assert.equal(env.doc.activeElement, env.control(ID, 'delete'));

    // A change of buttons rebuilds the row, but the armed state and the focus move to the new one.
    creator._onRecord(Object.assign({}, working, { status: 'failed', error: 'Out of quota.' }));
    assert.notEqual(env.row(ID), row);
    const rebuilt = env.control(ID, 'delete');
    assert.equal(rebuilt.textContent, 'Click again to delete');
    assert.equal(env.doc.activeElement, rebuilt);
    assert.ok(env.control(ID, 'retry'), 'the failed row has Retry');

    // The second click deletes.
    rebuilt.click();
    assert.equal(rebuilt.textContent, 'Deleting…');
    await settle();
    assert.deepEqual(env.requests.filter(r => r.method === 'DELETE').map(r => r.url), [`/characters/${ID}`]);
    assert.equal(env.row(ID), null);
    assert.deepEqual(calls.deleted, [ID]);
  });
});

test('the delete confirmation expires after DELETE_CONFIRM_MS even if the row was rebuilt', async (t) => {
  const working = record(ID, { status: 'queued' });
  await withEnv({ routes: listRoutes([working]) }, async env => {
    const { creator } = makeCreator(env);
    await creator.refreshList();
    t.mock.timers.enable({ apis: ['setTimeout'] });
    env.control(ID, 'delete').click();
    assert.ok(creator.deleteArmed.has(ID));
    creator._onRecord(Object.assign({}, working, { status: 'failed' }));   // rebuild
    assert.equal(env.control(ID, 'delete').textContent, 'Click again to delete');
    t.mock.timers.tick(3999);
    assert.equal(env.control(ID, 'delete').textContent, 'Click again to delete');
    t.mock.timers.tick(1);
    assert.equal(creator.deleteArmed.has(ID), false);
    assert.equal(env.control(ID, 'delete').textContent, 'Delete');
    assert.equal(env.control(ID, 'delete').classList.contains('cc-danger'), false);
  });
});

// ---------------------------------------------------------------------------
// Candidate portraits and reloads (SEC-4)
// ---------------------------------------------------------------------------

test('leaving the page asks while portraits are generated; a finished set is offered again after a reload', async () => {
  let release;
  const job = { job_id: 'job1', candidates: [{ index: 0, url: '/character-files/_candidates/job1/0.png', checks: null }, { index: 1, url: 'https://elsewhere/x.png' }] };
  const routes = { 'POST /characters/candidates': () => new Promise(r => { release = () => r({ body: job }); }) };
  const storage = createStorage();
  await withEnv({ routes, storage }, async env => {
    const { creator } = makeCreator(env);
    env.doc.getElementById('cc-description').value = 'A cheerful girl with short silver hair';
    const generating = creator._generate();
    const handlers = env.winListeners.filter(([t]) => t === 'beforeunload');
    assert.equal(handlers.length, 1, 'beforeunload is watched while generating');
    const event = { defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, returnValue: undefined };
    handlers[0][1](event);
    assert.equal(event.defaultPrevented, true);
    assert.equal(event.returnValue, '');
    await settle();
    release();
    await generating;
    assert.equal(env.winListeners.filter(([t]) => t === 'beforeunload').length, 0, 'released afterwards');
    assert.equal(creator.step, 'choose');
    const stored = JSON.parse(storage.getItem('character_candidate_job'));
    assert.equal(stored.id, 'job1');
    assert.deepEqual(stored.candidates.map(c => c.index), [0], 'only well-formed candidates are kept');
  });
  // "Reload": a new page with the same sessionStorage offers the same portraits.
  await withEnv({ storage }, async env => {
    const { creator } = makeCreator(env);
    assert.deepEqual(creator.job, { id: 'job1', candidates: [{ index: 0, url: '/character-files/_candidates/job1/0.png', checks: null }] });
    assert.equal(creator.step, 'choose');
    assert.equal(env.doc.getElementById('cc-candidates').children.length, 1);
    creator._resetToDescribe();
    assert.equal(storage.getItem('character_candidate_job'), null, 'cleared when the user starts over');
  });
  // A set older than 24 hours (the server deletes it) is dropped.
  storage.setItem('character_candidate_job', JSON.stringify({ id: 'old', candidates: job.candidates, savedAt: Date.now() - 25 * 3600 * 1000 }));
  await withEnv({ storage }, async env => {
    const { creator } = makeCreator(env);
    assert.equal(creator.job, null);
    assert.equal(creator.step, 'describe');
    assert.equal(storage.getItem('character_candidate_job'), null);
  });
});
