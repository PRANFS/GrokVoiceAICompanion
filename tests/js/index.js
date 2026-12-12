'use strict';
// Entry point for `node --test tests/js/`, the command in the plan (sections
// 4.3, 5.3, B9 and 7). Local file.
//
// Node 22 treats a directory given to `node --test` as a module path, so that
// command runs this index.js instead of searching the folder for tests. This
// file loads every *.test.js in tests/js and its subfolders, so they all report
// in this one run:
//   - a subfolder with its own index.js (tests/js/vendor/, the upstream
//     Anime2.5DRig tests) is loaded through that index.js;
//   - helpers/ holds shared code, not tests, and is skipped;
//   - inspect_fixture.js is a tool (not *.test.js) and is not run.
// New *.test.js files are picked up without editing this file.
// The glob form runs the same tests file by file, without this entry point:
//   node --test "tests/js/**/*.test.js"
const fs = require('node:fs');
const path = require('node:path');

const SKIP_DIRS = new Set(['helpers', 'node_modules']);

function loadTests(dir) {
  const entries = fs.readdirSync(dir, { withFileTypes: true })
    .sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
  for (const e of entries) {
    if (e.isFile() && e.name.endsWith('.test.js')) require(path.join(dir, e.name));
  }
  for (const e of entries) {
    if (!e.isDirectory() || SKIP_DIRS.has(e.name)) continue;
    const sub = path.join(dir, e.name);
    const index = path.join(sub, 'index.js');
    if (fs.existsSync(index)) require(index);
    else loadTests(sub);
  }
}

loadTests(__dirname);
