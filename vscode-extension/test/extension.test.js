// Runs without VS Code:
//  1. the official vscode-jsonrpc library (what VS Code itself uses) talks to the Python Assay
//     language server and gets diagnostics for an open and an edited document;
//  2. extension.js helpers run against a small fake `vscode` module.
// Usage: node test/extension.test.js   (ASSAY_PYTHON overrides the interpreter)

const assert = require('assert');
const cp = require('child_process');
const fs = require('fs');
const os = require('os');
const path = require('path');
const Module = require('module');
const rpc = require('vscode-jsonrpc/node');

const python = process.env.ASSAY_PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
const repoRoot = path.resolve(__dirname, '..', '..');

async function testServerWithOfficialJsonRpc() {
    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'assay-ext-'));
    fs.mkdirSync(path.join(tmp, '.git'));
    const file = path.join(tmp, 'app.py');
    const uri = require('url').pathToFileURL(file).href;

    const proc = cp.spawn(python, ['-m', 'astrix.cli.lsp_server'], { cwd: repoRoot, env: { ...process.env, PYTHONIOENCODING: 'utf-8' } });
    const conn = rpc.createMessageConnection(new rpc.StreamMessageReader(proc.stdout), new rpc.StreamMessageWriter(proc.stdin));
    const published = [];
    let wake = null;
    conn.onNotification('textDocument/publishDiagnostics', (p) => { published.push(p); if (wake) wake(); });
    conn.listen();
    const next = (pred, ms = 30000) => new Promise((resolve, reject) => {
        const t = setTimeout(() => reject(new Error('timed out waiting for diagnostics')), ms);
        const check = () => {
            const i = published.findIndex(pred);
            if (i >= 0) { clearTimeout(t); wake = null; resolve(published.splice(i, 1)[0]); } else { wake = check; }
        };
        check();
    });

    const init = await conn.sendRequest('initialize', { processId: process.pid, rootUri: null, capabilities: {}, initializationOptions: { debounceMs: 50 } });
    assert.strictEqual(init.serverInfo.name, 'Softably Assay');
    conn.sendNotification('initialized', {});

    conn.sendNotification('textDocument/didOpen', { textDocument: { uri, languageId: 'python', version: 1, text: '# ğüş\nprint(missing_name)\n' } });
    let d = await next((p) => p.uri === uri);
    assert.deepStrictEqual(d.diagnostics.map((x) => x.code), ['PY_UNDEFINED_SYMBOL']);
    assert.deepStrictEqual(d.diagnostics[0].range.start, { line: 1, character: 6 });

    conn.sendNotification('textDocument/didChange', { textDocument: { uri, version: 2 }, contentChanges: [{ text: 'missing_name = 1\nprint(missing_name)\n' }] });
    d = await next((p) => p.uri === uri && p.version === 2);
    assert.deepStrictEqual(d.diagnostics, []);

    await assert.rejects(conn.sendRequest('textDocument/hover', { textDocument: { uri }, position: { line: 0, character: 0 } }));

    await conn.sendRequest('shutdown');
    conn.sendNotification('exit');
    const code = await new Promise((resolve) => proc.on('exit', resolve));
    assert.strictEqual(code, 0);
    conn.dispose();
    fs.rmSync(tmp, { recursive: true, force: true });
    console.log('ok - language server works with vscode-jsonrpc (open, live edit, unknown request, shutdown)');
}

function fakeVscode() {
    class Range { constructor(a, b, c, d) { this.start = { line: a, character: b }; this.end = { line: c, character: d }; } }
    class Diagnostic { constructor(range, message, severity) { this.range = range; this.message = message; this.severity = severity; } }
    const sets = new Map();
    return {
        Range, Diagnostic,
        DiagnosticSeverity: { Error: 0, Warning: 1, Information: 2 },
        Uri: { file: (p) => ({ fsPath: p, scheme: 'file', toString: () => p }) },
        workspace: { textDocuments: [], getConfiguration: () => ({ get: () => undefined }) },
        _sets: sets,
        _collection: { clear: () => sets.clear(), set: (uri, d) => sets.set(uri.fsPath, d), delete: (uri) => sets.delete(uri.fsPath) }
    };
}

function testHelpers() {
    const vscode = fakeVscode();
    const load = Module._load;
    Module._load = function (request, ...rest) { return request === 'vscode' ? vscode : load.call(this, request, ...rest); };
    const ext = require('../extension.js');
    Module._load = load;

    const diag = ext._toDiagnostic({ line: 3, column: 5, code: 'CS0103', severity: 'WARNING', message: 'm' });
    assert.deepStrictEqual(diag.range.start, { line: 2, character: 4 });
    assert.strictEqual(diag.severity, 1);
    assert.strictEqual(diag.code, 'CS0103');
    console.log('ok - CLI diagnostics map to 0-based VS Code ranges and severities');

    assert.ok(ext._versionAtLeast('1.3.0', '1.3.0'));
    assert.ok(ext._versionAtLeast('1.10.0', '1.3.0'));
    assert.ok(!ext._versionAtLeast('1.2.0', '1.3.0'));
    assert.ok(!ext._versionAtLeast('0.9', '1.3.0'));
    console.log('ok - version check');
}

(async () => {
    testHelpers();
    await testServerWithOfficialJsonRpc();
})().catch((err) => { console.error('not ok -', err); process.exit(1); });
