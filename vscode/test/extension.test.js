'use strict';
// Runs the real extension against the real `evc` CLI on the demo fixture, with a recorded stand-in
// for the VS Code API.   node --test vscode/test
//
// Needs: python3 that can run make_demo.py, and EVC_TEST_PYTHON (default python3) with pytest, >= 3.12.

const test = require('node:test');
const assert = require('node:assert');
const cp = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const Module = require('node:module');

const ROOT = path.resolve(__dirname, '..', '..');
const PY = process.env.EVC_TEST_PYTHON || 'python3';
const fake = require('./fake-vscode');

function load() {
  const { api, state } = fake.create();
  const original = Module._load;
  Module._load = function (request, ...rest) {
    return request === 'vscode' ? api : original.call(this, request, ...rest);
  };
  const file = path.join(ROOT, 'vscode', 'extension.js');
  delete require.cache[file];
  const ext = require(file);
  Module._load = original;
  return { ext, api, state };
}

function demo() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'evc-ext-'));
  const repo = path.join(dir, 'demo');
  cp.execFileSync('python3', [path.join(ROOT, 'fixtures', 'make_demo.py'), repo], { stdio: 'pipe' });
  return repo;
}

async function settle(repo, timeoutMs = 90000) {
  const t0 = Date.now();
  await new Promise((r) => setTimeout(r, 120));          // let the debounce timer start the run
  while (repo.phase !== 'idle' || repo.timer && repo.timer._destroyed === false) {
    if (Date.now() - t0 > timeoutMs) throw new Error('evc did not settle');
    await new Promise((r) => setTimeout(r, 50));
  }
}

function start(dir, config = {}) {
  process.env.PYTHONPATH = ROOT;
  process.env.EVC_PYTHON = PY;
  const { ext, api, state } = load();
  state.config = Object.assign({ command: `${PY} -m evc` }, config);
  if (dir) state.addFolder(dir);
  const context = { subscriptions: [] };
  const { ui } = ext.activate(context);
  const repo = dir ? ui.repos.values().next().value : null;
  return { ext, api, state, ui, repo, dispose: () => context.subscriptions.forEach((d) => d.dispose && d.dispose()) };
}

const codes = (state, file) => (state.diagnostics.get(file) || []).map((d) => d.code.split(':')[0]).sort();

test('a change is drawn as diagnostics, lenses, line marks and a status', async () => {
  const dir = demo();
  const core = path.join(dir, 'src/cart/core.py');
  const s = start(dir);
  const editor = s.state.openEditor(core);
  await settle(s.repo);

  assert.deepStrictEqual(codes(s.state, core), ['changed', 'crash', 'pinned']);
  assert.deepStrictEqual(codes(s.state, path.join(dir, 'src/cart/report.py')), ['unverified']);
  assert.deepStrictEqual(codes(s.state, path.join(dir, 'tests/test_core.py')), ['integrity']);
  const crash = s.state.diagnostics.get(core).find((d) => d.code.startsWith('crash:'));
  assert.strictEqual(crash.severity, 0);
  assert.match(crash.message, /ZeroDivisionError/);
  assert.match(crash.relatedInformation[0].location.uri.fsPath, /tests\/test_report\.py$/);

  const lenses = s.ui.provideCodeLenses(editor.document).map((l) => l.command.title);
  assert.strictEqual(lenses.length, 3);
  assert.ok(lenses.some((t) => /새 함수 · 변경 전 테스트를 통해 실행됨/.test(t)));     // bulk_rate
  assert.ok(lenses.some((t) => /고정된 동작이 바뀜 · 변경 전 테스트 1개 실패/.test(t)));   // total
  assert.ok(lenses.some((t) => /새 예외 · 테스트는 통과/.test(t)));                     // average_unit_price

  assert.ok(editor.decorations.get('solid').length >= 4);       // changed lines that ran
  assert.deepStrictEqual(editor.decorations.get('dashed'), []);
  assert.strictEqual(s.state.status.text, '$(error) evc 1 $(question) 2');
  assert.ok(s.state.status.visible);
  s.dispose();
});

test('the quick fix acknowledges a confirm finding, and only that kind', async () => {
  const dir = demo();
  const core = path.join(dir, 'src/cart/core.py');
  const s = start(dir);
  const editor = s.state.openEditor(core);
  await settle(s.repo);
  const all = s.state.diagnostics.get(core);
  all.forEach((d) => { d.source = 'evc'; });
  const actions = s.ui.provideCodeActions(editor.document, null, { diagnostics: all });
  assert.strictEqual(actions.length, 1);                         // pinned yes; crash and changed no
  await s.api.commands.executeCommand(actions[0].command.command, ...actions[0].command.arguments);
  await settle(s.repo);
  assert.deepStrictEqual(codes(s.state, core), ['changed', 'crash']);
  assert.strictEqual(s.state.status.text, '$(error) evc 1 $(question) 1');
  s.dispose();
});

test('an edit made on disk by something else is picked up, fast findings first', async () => {
  const dir = demo();
  const core = path.join(dir, 'src/cart/core.py');
  const s = start(dir);
  await settle(s.repo);
  fs.writeFileSync(core, 'def broken(:\n');                       // what an agent might leave mid-way
  let sawFast = false;
  const refresh = s.ui.refresh.bind(s.ui);
  s.ui.refresh = (repo) => {
    refresh(repo);
    if (s.repo.phase === 'full' && codes(s.state, core).includes('syntax')) sawFast = true;
  };
  s.state.fire('fsChange', fake.Uri.file(core));
  await settle(s.repo);
  assert.ok(sawFast, 'the syntax error was on screen before the full run finished');
  assert.deepStrictEqual(codes(s.state, core), ['syntax']);
  assert.match(s.state.status.text, /\$\(error\) evc 1/);
  s.dispose();
});

test('typing marks results as stale and removes line marks until the next save', async () => {
  const dir = demo();
  const core = path.join(dir, 'src/cart/core.py');
  const s = start(dir);
  const editor = s.state.openEditor(core);
  await settle(s.repo);
  s.state.fire('edit', { document: editor.document, contentChanges: [{}] });
  assert.deepStrictEqual(editor.decorations.get('solid'), []);
  assert.ok(s.ui.provideCodeLenses(editor.document).every((l) => /저장 전 결과/.test(l.command.title)));
  s.state.fire('save', editor.document);
  await settle(s.repo);
  assert.ok(editor.decorations.get('solid').length >= 4);
  s.dispose();
});

test('a newer change supersedes the run in flight and leaves no stale result', async () => {
  const dir = demo();
  const s = start(dir);
  await settle(s.repo);
  for (let i = 0; i < 5; i++) { s.repo.schedule(0); await new Promise((r) => setTimeout(r, 30)); }
  await settle(s.repo);
  assert.strictEqual(s.repo.child, null);
  assert.strictEqual(s.state.status.text, '$(error) evc 1 $(question) 2');
  s.dispose();
});

test('a missing evc command is reported once and does not throw', async () => {
  const dir = demo();
  const s = start(dir, { command: 'evc-definitely-not-installed' });
  await settle(s.repo);
  s.repo.schedule(0);
  await settle(s.repo);
  assert.strictEqual(s.state.warnings.length, 1);
  assert.match(s.state.warnings[0], /찾을 수 없다/);
  assert.strictEqual(s.state.status.text, '$(warning) evc');
  s.dispose();
});

test('a folder that is not a git repository stays silent', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'evc-plain-'));
  const s = start(dir);
  await settle(s.repo);
  assert.strictEqual(s.repo.inactive, true);
  assert.strictEqual(s.state.warnings.length, 0);
  assert.strictEqual(s.state.status.visible, false);
  s.dispose();
});

test('detail views are built from the report alone', async () => {
  const dir = demo();
  const s = start(dir);
  await settle(s.repo);
  await s.api.commands.executeCommand('evc.showFunction', null, 'src/cart/core.py', 'total');
  await s.api.commands.executeCommand('evc.showReport');
  const [fn, report] = s.state.shown.map((d) => d.getText());
  assert.match(fn, /기준 `1350`/);
  assert.match(fn, /변경 `1230`/);
  assert.match(report, /error\[crash\]/);
  s.dispose();
});

test('a short command beside a running check does not orphan it', async () => {
  const dir = demo();
  const s = start(dir);
  await settle(s.repo);
  s.repo.schedule(0);
  await new Promise((r) => setTimeout(r, 250));              // the check is running now
  const running = s.repo.child;
  assert.ok(running);
  await s.repo.exec(['ack', '--help']);                       // any short evc command
  assert.strictEqual(s.repo.child, running, 'the handle of the check is still the check');
  await settle(s.repo);
  s.dispose();
});

test('a check killed from outside ends with a message, not a spinner', async () => {
  const dir = demo();
  const s = start(dir);
  await settle(s.repo);
  s.repo.schedule(0);
  while (!s.repo.child) await new Promise((r) => setTimeout(r, 20));
  s.repo.child.kill('SIGKILL');
  await settle(s.repo);
  assert.strictEqual(s.repo.phase, 'idle');
  assert.match(s.state.status.text, /\$\(warning\) evc/);
  assert.match(s.state.warnings[0], /신호/);
  s.dispose();
});

test('two workspace folders in one git repository show each finding once', async () => {
  const dir = demo();
  const { ext, api, state } = load();
  process.env.PYTHONPATH = ROOT; process.env.EVC_PYTHON = PY;
  state.config = { command: `${PY} -m evc` };
  state.addFolder(dir);
  state.addFolder(path.join(dir, 'src'));
  const context = { subscriptions: [] };
  const { ui } = ext.activate(context);
  const [a, b] = [...ui.repos.values()];
  await settle(a); await settle(b); await settle(a);
  assert.deepStrictEqual(codes(state, path.join(dir, 'src/cart/core.py')), ['changed', 'crash', 'pinned']);
  assert.strictEqual(state.status.text, '$(error) evc 1 $(question) 2');
  assert.ok((a.aliasOf === b) !== (b.aliasOf === a), 'exactly one folder defers to the other');
  context.subscriptions.forEach((d) => d.dispose && d.dispose());
});

test('a workspace opened through a symlink gets its diagnostics on the paths it uses', async () => {
  const dir = demo();
  const link = path.join(path.dirname(dir), 'link');
  fs.symlinkSync(dir, link);
  const s = start(link);
  const editor = s.state.openEditor(path.join(link, 'src/cart/core.py'));
  await settle(s.repo);
  assert.deepStrictEqual(codes(s.state, path.join(link, 'src/cart/core.py')), ['changed', 'crash', 'pinned']);
  assert.strictEqual(s.ui.provideCodeLenses(editor.document).length, 3);
  s.dispose();
});

test('a commit made elsewhere triggers a new check; evc itself never does', async () => {
  const dir = demo();
  const s = start(dir);
  await settle(s.repo);
  const before = s.repo.generation;
  await new Promise((r) => setTimeout(r, 2500));               // idle: nothing may re-trigger
  assert.strictEqual(s.repo.generation, before, 'no self-triggered checks');
  cp.execFileSync('git', ['-C', dir, 'commit', '-q', '-a', '-m', 'take it'], { stdio: 'pipe' });
  await new Promise((r) => setTimeout(r, 1500));
  await settle(s.repo);
  assert.ok(s.repo.generation > before, 'the commit was noticed');
  assert.deepStrictEqual(codes(s.state, path.join(dir, 'src/cart/core.py')), []);
  s.dispose();
});
