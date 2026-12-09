'use strict';
// evc for VS Code. One file, no dependencies, no build step.
//
// The extension holds no logic of its own. It runs `evc check --json` and puts
// the report where the work happens:
//   diagnostics      squiggle at the line, entry in Problems, hover with the witness
//   CodeLens         one line of evidence above every changed function
//   line evidence    left border on changed lines: ran / did not run
//   status bar       the verdict, and a spinner while tests run
//   quick fix        "intended change" on confirm findings (runs `evc ack`)
//
// It re-checks when a Python file changes on disk, whoever changed it: a save in
// this editor, an agent editing in a terminal, a git checkout.
//
// Every check is two runs: `--fast` (no tests, answers in well under a second),
// then the full one. A newer change cancels the run in flight.

const vscode = require('vscode');
const cp = require('child_process');
const fs = require('fs');
const path = require('path');

const SEVERITY = { error: 0, warning: 1, info: 2, hint: 3 };   // vscode.DiagnosticSeverity
const FAST_KINDS = new Set(['syntax', 'integrity', 'policy']);           // what `--fast` can decide on its own
const DEBOUNCE_MS = 400;

function cfg(key) {
  return vscode.workspace.getConfiguration('evc').get(key);
}

// ---------------------------------------------------------------------------------------------
// One checked repository (= one workspace folder)
// ---------------------------------------------------------------------------------------------
class Repo {
  constructor(folder, ui) {
    this.folder = folder;                 // vscode.WorkspaceFolder
    this.ui = ui;
    this.root = folder.uri.fsPath;        // replaced by the git root the first report names
    this.report = null;                   // last FULL report
    this.diagnostics = [];                // what is shown now (fast findings + behaviour findings)
    this.functions = [];
    this.generation = 0;
    this.child = null;
    this.timer = null;
    this.phase = 'idle';                  // idle | fast | full
    this.problem = null;                  // why the last run produced nothing, if so
    this.inactive = false;                // not a git repository: stay silent
    this.aliasOf = null;                  // another workspace folder already shows this git repository
    this.gitWatch = null;
    this.dirty = new Set();               // documents edited since the report was made
  }

  schedule(delay = DEBOUNCE_MS) {
    if (this.aliasOf) return this.aliasOf.schedule(delay);
    if (this.inactive) return;
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.run(), delay);
  }

  cancel() {
    clearTimeout(this.timer);
    this.generation++;
    if (this.child) {
      try { this.child.kill('SIGTERM'); } catch (e) { /* already gone */ }
      this.child = null;
    }
  }

  // `track` is true only for check runs: they are the ones a newer change must be able to stop.
  // Short commands (ack, init) run beside them and must not take over the handle.
  exec(args, track = false) {
    const parts = String(cfg('command') || 'evc').trim().split(/\s+/);
    const env = Object.assign({}, process.env);
    if (cfg('python')) env.EVC_PYTHON = cfg('python');
    return new Promise((resolve) => {
      let out = '', err = '';
      let child;
      try {
        child = cp.spawn(parts[0], parts.slice(1).concat(args), { cwd: this.folder.uri.fsPath, env });
      } catch (e) {
        return resolve({ error: 'spawn', detail: String(e) });
      }
      if (track) this.child = child;
      child.stdout.on('data', (d) => { if (out.length < 32e6) out += d; });
      child.stderr.on('data', (d) => { if (err.length < 1e5) err += d; });
      child.on('error', (e) => resolve({ error: e.code === 'ENOENT' ? 'notfound' : 'spawn', detail: String(e) }));
      child.on('close', (code, signal) => {
        if (this.child === child) this.child = null;
        if (signal) return resolve({ cancelled: true, signal });
        resolve({ code, out, err });
      });
    });
  }

  async run() {
    this.cancel();
    const gen = this.generation;
    this.problem = null;
    for (const phase of ['fast', 'full']) {
      this.phase = phase;
      this.ui.refresh(this);
      const args = phase === 'fast'
        ? ['check', '--fast', '--json']
        : ['check', '--json', '--budget', String(cfg('budgetSeconds') || 60)];
      const r = await this.exec(args, true);
      if (gen !== this.generation) return;          // superseded while it ran
      if (r.cancelled) {                            // killed, and not by us: say so instead of spinning forever
        this.phase = 'idle';
        this.problem = `evc 가 신호(${r.signal})로 종료됐다. 다시 검사하려면 "evc: 지금 검사".`;
        this.ui.log(`[${this.folder.name}] ${this.problem}`);
        this.ui.refresh(this);
        return;
      }
      let report = null;
      if (!r.error) {
        try { report = JSON.parse(r.out); } catch (e) { /* handled below */ }
      }
      if (!report) {
        this.phase = 'idle';
        if (r.err && /git 저장소|not a git repository/i.test(r.err)) {
          this.inactive = true;
          this.problem = null;
        } else {
          this.problem = r.error === 'notfound'
            ? `"${cfg('command')}" 명령을 찾을 수 없다. 설정 evc.command 를 확인한다 (예: "python3 -m evc").`
            : `evc 가 보고를 내지 못했다: ${(r.err || r.detail || '').trim().split('\n').slice(-2).join(' ')}`;
          this.ui.log(`[${this.folder.name}] ${this.problem}`);
        }
        this.ui.refresh(this);
        return;
      }
      this.apply(report, phase === 'fast');
      if (this.aliasOf) break;                      // another folder shows this repository: stop here
    }
    this.phase = 'idle';
    this.ui.refresh(this);
  }

  apply(report, partial) {
    this.setRoot(report.root);
    if (this.aliasOf) return;
    if (partial) {
      // Fast run: its own findings are fresh. Behaviour findings of the previous full run stay on
      // screen until the full run replaces them; removing them for a few seconds would only flicker.
      const keep = this.diagnostics.filter((d) => !FAST_KINDS.has(d.kind));
      this.diagnostics = report.diagnostics.concat(keep);
      if (!this.functions.length) this.functions = report.functions || [];
    } else {
      this.report = report;
      this.diagnostics = report.diagnostics;
      this.functions = report.functions || [];
      this.dirty.clear();
    }
    this.ui.refresh(this);
  }

  // evc reports the repository root as a real path. The editor may have the folder open through a
  // symlink, or the folder may be a subdirectory of the repository. `root` is the repository root
  // spelled the way this workspace spells its paths, so that URIs match the open documents.
  setRoot(realRoot) {
    if (!realRoot) return;
    let shown = realRoot;
    try {
      const folder = this.folder.uri.fsPath;
      shown = path.normalize(path.join(folder, path.relative(fs.realpathSync(folder), realRoot)));
    } catch (e) { /* keep the real path */ }
    if (shown === this.root && this.gitWatch) return;
    this.root = shown;
    // Two workspace folders inside one git repository would show every finding twice.
    for (const other of this.ui.repos.values()) {
      if (other !== this && !other.aliasOf && !other.inactive && other.realRoot === realRoot) {
        this.aliasOf = other;
        this.diagnostics = [];
        this.functions = [];
        clearTimeout(this.timer);
        return;
      }
    }
    this.realRoot = realRoot;
    // A commit, checkout or reset changes what "the uncommitted change" is without touching a source file.
    // The reflog is appended on commit, checkout, reset and merge, and on nothing evc itself does.
    // (The index is no use as a signal: even `git status` may rewrite it.)
    try {
      if (this.gitWatch) this.gitWatch.close();
      this.gitWatch = fs.watch(path.join(realRoot, '.git', 'logs'), (event, name) => {
        if (name === 'HEAD') this.schedule(800);
      });
    } catch (e) { /* no reflog, a worktree or a submodule: focus changes still trigger a check */ }
  }

  dispose() {
    this.cancel();
    if (this.gitWatch) { try { this.gitWatch.close(); } catch (e) { /* gone */ } this.gitWatch = null; }
  }

  rel(uri) {
    const r = path.relative(this.root, uri.fsPath);
    return r.startsWith('..') ? null : r.split(path.sep).join('/');
  }

  uri(rel) {
    return vscode.Uri.file(path.join(this.root, rel));
  }

  counts() {
    const c = { block: 0, confirm: 0, inform: 0 };
    for (const d of this.diagnostics) c[d.gate] = (c[d.gate] || 0) + 1;
    return c;
  }
}

// ---------------------------------------------------------------------------------------------
// Words
// ---------------------------------------------------------------------------------------------
function lensTitle(f, running, dirty) {
  const k = (f.failing_tests || []).length;
  let t;
  switch (f.status) {
    case 'regress': t = `$(error) evc: 변경 전 테스트 ${k}개 실패`; break;
    case 'pinned': t = k ? `$(question) evc: 고정된 동작이 바뀜 · 변경 전 테스트 ${k}개 실패 (그 테스트도 수정됨)`
                         : '$(question) evc: 새 예외 (운반한 테스트가 수정됨)'; break;
    case 'crash': t = '$(error) evc: 새 예외 · 테스트는 통과'; break;
    case 'changed': t = `$(diff) evc: 호출 ${f.compared}개 중 ${f.changed}개 결과 달라짐`; break;
    case 'same': t = `$(check) evc: 동작 같음 · 호출 ${f.compared}개 비교`; break;
    case 'uncomparable': t = '$(circle-slash) evc: 호출은 있었지만 비교 불가'; break;
    case 'no-carrier': t = '$(circle-slash) evc: 실행 증거 없음 · 변경 전 테스트가 실행하지 않음'; break;
    case 'new-executed': t = '$(add) evc: 새 함수 · 변경 전 테스트를 통해 실행됨'; break;
    case 'new-unexecuted': t = '$(circle-slash) evc: 새 함수 · 실행 증거 없음'; break;
    default: t = running ? '$(sync~spin) evc: 검사 중' : 'evc: 동작 검사 전';
  }
  if (running && f.status !== 'pending') t += ' · 다시 검사 중';
  else if (dirty) t += ' · 저장 전 결과';
  return t;
}

const STATUS_WORDS = {
  regress: '손대지 않은 변경 전 테스트가 실패한다',
  pinned: '변경 전 테스트가 고정하던 동작이 바뀌었고, 이 변경은 그 테스트(또는 테스트가 기대는 코드)도 고쳤다',
  crash: '같은 입력에서 전에는 값을 돌려주던 호출이 예외를 낸다. 테스트는 통과한다',
  changed: '같은 입력에서 결과가 달라졌다',
  same: '비교한 모든 호출의 결과가 같다',
  uncomparable: '호출은 있었지만 입력이 달라졌거나 실행마다 값이 달라 비교하지 못했다',
  'no-carrier': '변경 전 테스트가 이 함수를 실행하지 않는다',
  'new-executed': 'HEAD에 없는 새 함수다. 변경 전 테스트가 다른 함수를 거쳐 실행했다',
  'new-unexecuted': 'HEAD에 없는 새 함수다. 변경 전 테스트는 이 함수를 실행하지 않는다',
  pending: '동작 검사를 아직 하지 않았다',
};

function functionDetail(f) {
  const L = [`# evc · ${f.qualname}`, '', `${f.file}:${f.line}`, '', `**${f.status}** ${STATUS_WORDS[f.status] || ''}`, '',
    `- 비교한 호출 ${f.compared}개, 결과가 달라진 호출 ${f.changed}개`,
    `- 이 함수를 실행한 변경 전 테스트 ${f.carriers}개`];
  const cl = f.changed_lines || {};
  if ((cl.executed || []).length) L.push(`- 실행된 변경 줄: ${cl.executed.join(', ')}`);
  if ((cl.missed || []).length) L.push(`- 실행되지 않은 변경 줄: ${cl.missed.join(', ')}`);
  if ((cl.unknown || []).length) L.push(`- 실행 여부를 모르는 변경 줄: ${cl.unknown.join(', ')}`);
  if ((f.witnesses || []).length) {
    L.push('', '## 달라진 호출', '');
    for (const w of f.witnesses) {
      L.push(`- 입력 \`${JSON.stringify(w.args)}\``, `  - 기준 \`${w.base}\``, `  - 변경 \`${w.head}\``, `  - 운반한 테스트 ${w.test}`);
    }
  }
  if ((f.failing_tests || []).length) {
    L.push('', '## 실패한 변경 전 테스트', '');
    for (const t of f.failing_tests) L.push(`- ${t}`);
  }
  L.push('', '기준은 변경 전(HEAD)의 테스트다. 이 변경과 함께 고치거나 새로 쓴 테스트는 증거로 세지 않는다.');
  return L.join('\n');
}

function reportText(repo) {
  if (!repo.report) return `# evc\n\n${repo.problem || '아직 보고가 없다.'}`;
  const r = repo.report, s = r.stats;
  const L = ['# evc 보고', '', `HEAD ${String(r.head).slice(0, 10)} · ${r.seconds}초 · 동작 검사: ${s.behavior}`, '',
    `변경 함수 ${s.functions}개 중 동작 비교 ${s.compared}개 (결과 같음 ${s.unchanged}개), 확인된 항목 ${s.acknowledged}개`, ''];
  if (!r.diagnostics.length) L.push('발견 없음.');
  for (const d of r.diagnostics) {
    L.push(`- **${d.gate === 'block' ? 'error' : d.gate}[${d.kind}]** ${d.file}:${d.line} ${d.message} \`${d.id}\``);
    for (const x of d.detail || []) L.push(`  - ${x}`);
  }
  L.push('', '## 함수별', '');
  for (const f of r.functions || []) L.push(`- ${f.file}:${f.line} \`${f.qualname}\` ${f.status} (비교 ${f.compared}, 달라짐 ${f.changed}, 운반 테스트 ${f.carriers})`);
  return L.join('\n');
}

// ---------------------------------------------------------------------------------------------
// Everything on screen
// ---------------------------------------------------------------------------------------------
class UI {
  constructor(context) {
    this.repos = new Map();               // workspace folder uri -> Repo
    this.enabled = true;
    this.collection = vscode.languages.createDiagnosticCollection('evc');
    this.status = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 10);
    this.status.command = 'evc.showReport';
    this.output = vscode.window.createOutputChannel('evc');
    this.lensChanged = new vscode.EventEmitter();
    this.docChanged = new vscode.EventEmitter();
    this.docs = new Map();                // virtual document uri -> text
    this.warned = new Set();
    this.ran = vscode.window.createTextEditorDecorationType({
      isWholeLine: true, borderStyle: 'solid', borderWidth: '0 0 0 3px',
      borderColor: new vscode.ThemeColor('testing.iconPassed'),
    });
    this.missed = vscode.window.createTextEditorDecorationType({
      isWholeLine: true, borderStyle: 'dashed', borderWidth: '0 0 0 3px',
      borderColor: new vscode.ThemeColor('editorWarning.foreground'),
      overviewRulerColor: new vscode.ThemeColor('editorWarning.foreground'),
      overviewRulerLane: vscode.OverviewRulerLane.Left,
    });
    context.subscriptions.push(this.collection, this.status, this.output, this.lensChanged, this.docChanged,
      this.ran, this.missed);
  }

  log(line) {
    this.output.appendLine(`${new Date().toISOString().slice(11, 19)} ${line}`);
  }

  syncFolders() {
    const live = new Set();
    for (const folder of vscode.workspace.workspaceFolders || []) {
      if (folder.uri.scheme !== 'file') continue;
      const key = folder.uri.toString();
      live.add(key);
      if (!this.repos.has(key)) {
        const repo = new Repo(folder, this);
        this.repos.set(key, repo);
        if (this.enabled) repo.schedule(50);
      }
    }
    for (const [key, repo] of this.repos) {
      if (!live.has(key)) {
        repo.dispose();
        this.repos.delete(key);
        for (const other of this.repos.values()) {       // a folder that deferred to the removed one takes over
          if (other.aliasOf === repo) { other.aliasOf = null; other.schedule(50); }
        }
      }
    }
    this.refreshAll();
  }

  repoFor(uri) {
    if (!uri || uri.scheme !== 'file') return null;
    const folder = vscode.workspace.getWorkspaceFolder(uri);
    const repo = folder ? this.repos.get(folder.uri.toString()) || null : null;
    return repo && repo.aliasOf ? repo.aliasOf : repo;
  }

  anyRepo() {
    const active = vscode.window.activeTextEditor;
    return (active && this.repoFor(active.document.uri)) || this.repos.values().next().value || null;
  }

  // --- drawing -------------------------------------------------------------------------------
  refresh(repo) {
    this.drawDiagnostics();
    this.lensChanged.fire();
    for (const editor of vscode.window.visibleTextEditors) this.decorate(editor);
    this.drawStatus();
    if (repo && repo.problem && !this.warned.has(repo.problem)) {
      this.warned.add(repo.problem);
      vscode.window.showWarningMessage(`evc: ${repo.problem}`);
    }
  }

  refreshAll() { this.refresh(null); }

  drawDiagnostics() {
    const byUri = new Map();
    for (const repo of this.repos.values()) {
      for (const d of repo.diagnostics) {
        const uri = repo.uri(d.file);
        const line = Math.max(0, d.line - 1);
        const diag = new vscode.Diagnostic(new vscode.Range(line, 0, line, 400),
          d.message + ((d.detail || []).length ? '\n' + d.detail.join('\n') : '') + (d.help ? '\nhelp: ' + d.help : ''),
          SEVERITY[d.severity]);
        diag.source = 'evc';
        diag.code = `${d.kind}:${d.id}`;
        if ((d.related || []).length) {
          diag.relatedInformation = d.related.map((r) => new vscode.DiagnosticRelatedInformation(
            new vscode.Location(repo.uri(r.file), new vscode.Range(Math.max(0, r.line - 1), 0, Math.max(0, r.line - 1), 400)),
            r.message));
        }
        const key = uri.toString();
        if (!byUri.has(key)) byUri.set(key, [uri, []]);
        byUri.get(key)[1].push(diag);
      }
    }
    this.collection.clear();
    for (const [uri, list] of byUri.values()) this.collection.set(uri, list);
  }

  decorate(editor) {
    const repo = this.repoFor(editor.document.uri);
    const ran = [], missed = [];
    const show = repo && cfg('showLineEvidence') && !repo.dirty.has(editor.document.uri.toString());
    if (show) {
      const rel = repo.rel(editor.document.uri);
      for (const f of repo.functions) {
        if (f.file !== rel) continue;
        const cl = f.changed_lines || {};
        for (const n of cl.executed || []) ran.push(new vscode.Range(n - 1, 0, n - 1, 0));
        for (const n of cl.missed || []) missed.push(new vscode.Range(n - 1, 0, n - 1, 0));
      }
    }
    editor.setDecorations(this.ran, ran);
    editor.setDecorations(this.missed, missed);
  }

  drawStatus() {
    const repos = [...this.repos.values()].filter((r) => !r.inactive && !r.aliasOf);
    if (!repos.length) { this.status.hide(); return; }
    const running = repos.some((r) => r.phase !== 'idle');
    const problem = repos.map((r) => r.problem).find(Boolean);
    const c = { block: 0, confirm: 0, inform: 0 };
    for (const r of repos) { const x = r.counts(); c.block += x.block; c.confirm += x.confirm; c.inform += x.inform; }
    let text;
    if (!this.enabled) text = '$(circle-slash) evc 꺼짐';
    else if (problem) text = '$(warning) evc';
    else if (c.block) text = `$(error) evc ${c.block}` + (c.confirm ? ` $(question) ${c.confirm}` : '');
    else if (c.confirm) text = `$(question) evc ${c.confirm}`;
    else text = '$(check) evc';
    if (running) text = text.replace(/^\$\([a-z-]+\)/, '$(sync~spin)');
    this.status.text = text;
    this.status.backgroundColor = c.block && this.enabled && !problem
      ? new vscode.ThemeColor('statusBarItem.errorBackground') : undefined;
    const last = repos.map((r) => r.report).find(Boolean);
    this.status.tooltip = problem || (`evc: 차단 ${c.block}, 확인 필요 ${c.confirm}, 참고 ${c.inform}`
      + (running ? ' · 검사 중' : '') + (last ? ` · 마지막 검사 ${last.seconds}초` : ''));
    this.status.show();
  }

  // --- providers -----------------------------------------------------------------------------
  provideCodeLenses(document) {
    const repo = this.repoFor(document.uri);
    if (!repo || !cfg('showCodeLens')) return [];
    const rel = repo.rel(document.uri);
    const dirty = repo.dirty.has(document.uri.toString());
    const lenses = [];
    for (const f of repo.functions) {
      if (f.file !== rel) continue;
      const line = Math.min(Math.max(0, f.line - 1), Math.max(0, document.lineCount - 1));
      lenses.push(new vscode.CodeLens(new vscode.Range(line, 0, line, 0), {
        title: lensTitle(f, repo.phase !== 'idle', dirty),
        command: 'evc.showFunction',
        arguments: [repo.folder.uri.toString(), f.file, f.qualname],
      }));
    }
    return lenses;
  }

  provideCodeActions(document, range, context) {
    const repo = this.repoFor(document.uri);
    if (!repo) return [];
    const actions = [];
    for (const diag of context.diagnostics) {
      if (diag.source !== 'evc' || typeof diag.code !== 'string') continue;
      const [kind, id] = diag.code.split(':');
      if (kind !== 'pinned' && kind !== 'integrity') continue;      // only a human-confirmable finding
      const action = new vscode.CodeAction('evc: 의도한 변경으로 확인 (ack)', vscode.CodeActionKind.QuickFix);
      action.diagnostics = [diag];
      action.command = { title: 'ack', command: 'evc.ack', arguments: [repo.folder.uri.toString(), id] };
      actions.push(action);
    }
    return actions;
  }

  async show(name, text) {
    const uri = vscode.Uri.parse(`evc-report:/${encodeURIComponent(name)}.md`);
    this.docs.set(uri.toString(), text);
    this.docChanged.fire(uri);
    const doc = await vscode.workspace.openTextDocument(uri);
    await vscode.window.showTextDocument(doc, { viewColumn: vscode.ViewColumn.Beside, preview: true, preserveFocus: true });
  }
}

// ---------------------------------------------------------------------------------------------
function activate(context) {
  const ui = new UI(context);
  const sub = (d) => context.subscriptions.push(d);
  const python = { language: 'python', scheme: 'file' };
  // Findings appear in every language evc checks; per-function lenses exist where calls are compared (Python).
  const checked = ['python', 'go', 'typescript', 'typescriptreact', 'javascript', 'javascriptreact', 'rust', 'c', 'cpp', 'java']
    .map((language) => ({ language, scheme: 'file' }));

  sub(vscode.languages.registerCodeLensProvider(python, {
    onDidChangeCodeLenses: ui.lensChanged.event,
    provideCodeLenses: (doc) => ui.provideCodeLenses(doc),
  }));
  sub(vscode.languages.registerCodeActionsProvider(checked, {
    provideCodeActions: (doc, range, ctx) => ui.provideCodeActions(doc, range, ctx),
  }, { providedCodeActionKinds: [vscode.CodeActionKind.QuickFix] }));
  sub(vscode.workspace.registerTextDocumentContentProvider('evc-report', {
    onDidChange: ui.docChanged.event,
    provideTextDocumentContent: (uri) => ui.docs.get(uri.toString()) || '',
  }));

  const changedOnDisk = (uri) => {
    if (!ui.enabled || !cfg('runOnChange')) return;
    if (/[\\/]\.evc[\\/]/.test(uri.fsPath)) return;
    const repo = ui.repoFor(uri);
    if (repo) repo.schedule();
  };
  // Disk changes cover saves from this editor and edits made by anything else (an agent, git).
  const watcher = vscode.workspace.createFileSystemWatcher(
    '**/{*.py,*.pyi,*.go,*.ts,*.tsx,*.mts,*.cts,*.js,*.jsx,*.mjs,*.cjs,*.rs,*.c,*.h,*.cc,*.cpp,*.cxx,*.hpp,*.java,*.awk,'
    + '*.contract.json,go.mod,package.json,tsconfig.json,Cargo.toml,compile_commands.json,evc.toml}');
  sub(watcher);
  sub(watcher.onDidChange(changedOnDisk));
  sub(watcher.onDidCreate(changedOnDisk));
  sub(watcher.onDidDelete(changedOnDisk));
  sub(vscode.workspace.onDidSaveTextDocument((doc) => changedOnDisk(doc.uri)));

  sub(vscode.workspace.onDidChangeTextDocument((e) => {
    const repo = ui.repoFor(e.document.uri);
    if (!repo || !e.contentChanges.length) return;
    const key = e.document.uri.toString();
    if (!repo.dirty.has(key)) {           // line numbers no longer match the report: say so, drop line marks
      repo.dirty.add(key);
      ui.lensChanged.fire();
      for (const editor of vscode.window.visibleTextEditors) {
        if (editor.document === e.document) ui.decorate(editor);
      }
    }
  }));
  sub(vscode.window.onDidChangeVisibleTextEditors((editors) => editors.forEach((ed) => ui.decorate(ed))));
  sub(vscode.workspace.onDidChangeWorkspaceFolders(() => ui.syncFolders()));
  sub(vscode.workspace.onDidChangeConfiguration((e) => {
    if (e.affectsConfiguration('evc')) ui.refreshAll();
  }));
  sub(vscode.window.onDidChangeWindowState((state) => {
    // A commit or checkout made elsewhere changes what "the uncommitted change" is.
    if (state.focused && ui.enabled && cfg('runOnChange')) for (const r of ui.repos.values()) r.schedule(800);
  }));

  const repoByKey = (key) => (key && ui.repos.get(key)) || ui.anyRepo();
  sub(vscode.commands.registerCommand('evc.check', () => {
    for (const r of ui.repos.values()) { r.inactive = false; r.problem = null; r.schedule(0); }
  }));
  sub(vscode.commands.registerCommand('evc.toggle', () => {
    ui.enabled = !ui.enabled;
    for (const r of ui.repos.values()) { if (ui.enabled) r.schedule(0); else r.cancel(), r.phase = 'idle'; }
    ui.refreshAll();
  }));
  sub(vscode.commands.registerCommand('evc.showReport', () => {
    const repo = ui.anyRepo();
    if (repo) return ui.show('evc-report', reportText(repo));
  }));
  sub(vscode.commands.registerCommand('evc.showFunction', (key, file, qualname) => {
    const repo = repoByKey(key);
    const f = repo && repo.functions.find((x) => x.file === file && x.qualname === qualname);
    if (f) return ui.show(`evc-${qualname}`, functionDetail(f));
  }));
  sub(vscode.commands.registerCommand('evc.ack', async (key, id) => {
    const repo = repoByKey(key);
    if (!repo || !id) return;
    const r = await repo.exec(['ack', id]);
    ui.log(`[${repo.folder.name}] ack ${id}: ${(r.out || r.err || r.error || '').trim()}`);
    repo.schedule(0);
  }));
  sub(vscode.commands.registerCommand('evc.ackPick', async () => {
    const repo = ui.anyRepo();
    if (!repo) return;
    const items = repo.diagnostics.filter((d) => d.gate === 'confirm')
      .map((d) => ({ label: `${d.kind} ${d.file}:${d.line}`, detail: d.message, id: d.id }));
    if (!items.length) return vscode.window.showInformationMessage('evc: 확인할 항목이 없다.');
    const pick = await vscode.window.showQuickPick(items, { placeHolder: '의도한 변경으로 확인할 항목' });
    if (pick) return vscode.commands.executeCommand('evc.ack', repo.folder.uri.toString(), pick.id);
  }));
  sub(vscode.commands.registerCommand('evc.installClaudeHooks', async () => {
    const repo = ui.anyRepo();
    if (!repo) return;
    const r = await repo.exec(['init', '--claude']);
    vscode.window.showInformationMessage(r.code === 0 ? 'evc: .claude/settings.json 에 hook을 썼다.'
      : `evc: hook 설치 실패. ${(r.err || r.error || '').trim()}`);
  }));
  sub({ dispose: () => { for (const r of ui.repos.values()) r.dispose(); } });

  ui.syncFolders();
  return { ui };                          // for tests
}

function deactivate() {}

module.exports = { activate, deactivate, lensTitle, functionDetail, reportText };
