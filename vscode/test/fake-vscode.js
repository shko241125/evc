'use strict';
// A stand-in for the `vscode` module: just enough of the API surface the extension touches, with
// everything the extension draws recorded so that a test can look at it. Not a simulator of VS Code.
const path = require('path');

class Uri {
  constructor(scheme, fsPath) { this.scheme = scheme; this.fsPath = fsPath; this.path = fsPath; }
  static file(p) { return new Uri('file', path.resolve(p)); }
  static parse(s) { const i = s.indexOf(':'); return new Uri(s.slice(0, i), s.slice(i + 1)); }
  toString() { return `${this.scheme}://${this.fsPath}`; }
}
class Position { constructor(line, character) { this.line = line; this.character = character; } }
class Range {
  constructor(a, b, c, d) { this.start = new Position(a, b); this.end = new Position(c, d); }
}
class Location { constructor(uri, range) { this.uri = uri; this.range = range; } }
class Diagnostic { constructor(range, message, severity) { this.range = range; this.message = message; this.severity = severity; } }
class DiagnosticRelatedInformation { constructor(location, message) { this.location = location; this.message = message; } }
class CodeLens { constructor(range, command) { this.range = range; this.command = command; } }
class CodeAction { constructor(title, kind) { this.title = title; this.kind = kind; } }
class ThemeColor { constructor(id) { this.id = id; } }
class EventEmitter {
  constructor() { this.listeners = []; this.fired = 0; this.event = (fn) => { this.listeners.push(fn); return { dispose() {} }; }; }
  fire(x) { this.fired++; for (const fn of this.listeners) fn(x); }
  dispose() {}
}

function create() {
  const state = {
    config: {}, folders: [], editors: [], diagnostics: new Map(), commands: new Map(), handlers: {},
    warnings: [], infos: [], shown: [], status: null, providers: {}, quickPick: null, contentProviders: {},
  };
  const on = (name) => (fn) => { (state.handlers[name] = state.handlers[name] || []).push(fn); return { dispose() {} }; };
  const defaults = { command: 'evc', python: '', budgetSeconds: 60, runOnChange: true, showCodeLens: true, showLineEvidence: true };
  const api = {
    Uri, Position, Range, Location, Diagnostic, DiagnosticRelatedInformation, CodeLens, CodeAction, ThemeColor, EventEmitter,
    DiagnosticSeverity: { Error: 0, Warning: 1, Information: 2, Hint: 3 },
    StatusBarAlignment: { Left: 1, Right: 2 },
    ViewColumn: { Beside: -2 },
    OverviewRulerLane: { Left: 1 },
    CodeActionKind: { QuickFix: 'quickfix' },
    workspace: {
      get workspaceFolders() { return state.folders; },
      getWorkspaceFolder(uri) {
        return state.folders.find((f) => uri.fsPath === f.uri.fsPath || uri.fsPath.startsWith(f.uri.fsPath + path.sep));
      },
      getConfiguration() { return { get: (k) => (k in state.config ? state.config[k] : defaults[k]) }; },
      createFileSystemWatcher() {
        return { onDidChange: on('fsChange'), onDidCreate: on('fsCreate'), onDidDelete: on('fsDelete'), dispose() {} };
      },
      onDidSaveTextDocument: on('save'),
      onDidChangeTextDocument: on('edit'),
      onDidChangeWorkspaceFolders: on('folders'),
      onDidChangeConfiguration: on('config'),
      registerTextDocumentContentProvider(scheme, p) { state.contentProviders[scheme] = p; return { dispose() {} }; },
      async openTextDocument(uri) {
        return { uri, getText: () => state.contentProviders[uri.scheme].provideTextDocumentContent(uri) };
      },
    },
    window: {
      get visibleTextEditors() { return state.editors; },
      get activeTextEditor() { return state.editors[0]; },
      createStatusBarItem() {
        state.status = { text: '', tooltip: '', visible: false, show() { this.visible = true; }, hide() { this.visible = false; }, dispose() {} };
        return state.status;
      },
      createOutputChannel() { state.log = []; return { appendLine: (l) => state.log.push(l), dispose() {} }; },
      createTextEditorDecorationType(opts) { return { opts, dispose() {} }; },
      showWarningMessage(m) { state.warnings.push(m); },
      showInformationMessage(m) { state.infos.push(m); },
      async showQuickPick(items) { return state.quickPick ? state.quickPick(items) : undefined; },
      async showTextDocument(doc) { state.shown.push(doc); },
      onDidChangeVisibleTextEditors: on('editors'),
      onDidChangeWindowState: on('window'),
    },
    languages: {
      createDiagnosticCollection() {
        return {
          clear() { state.diagnostics.clear(); },
          set(uri, list) { state.diagnostics.set(uri.fsPath, list); },
          dispose() {},
        };
      },
      registerCodeLensProvider(sel, p) { state.providers.lens = p; return { dispose() {} }; },
      registerCodeActionsProvider(sel, p) { state.providers.actions = p; return { dispose() {} }; },
    },
    commands: {
      registerCommand(name, fn) { state.commands.set(name, fn); return { dispose() {} }; },
      executeCommand(name, ...args) { return state.commands.get(name)(...args); },
    },
  };
  // helpers for tests
  state.addFolder = (dir) => { state.folders.push({ uri: Uri.file(dir), name: path.basename(dir), index: state.folders.length }); };
  state.openEditor = (file, lineCount = 200) => {
    const editor = { document: { uri: Uri.file(file), lineCount }, decorations: new Map(),
      setDecorations(type, ranges) { this.decorations.set(type.opts.borderStyle, ranges.map((r) => r.start.line + 1)); } };
    state.editors.push(editor);
    return editor;
  };
  state.fire = (name, arg) => (state.handlers[name] || []).forEach((fn) => fn(arg));
  return { api, state };
}

module.exports = { create, Uri };
