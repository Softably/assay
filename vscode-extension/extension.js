// Softably Assay for VS Code.
//
// Live diagnostics come from the Assay language server (`python -m astrix.cli.lsp_server`),
// started through vscode-languageclient. Workspace checks, test runs and audit reports call the
// Assay CLI and read its JSON output. Every process is started without a shell, with arguments
// as an array, so file paths can never be read as shell syntax.

const vscode = require('vscode');
const path = require('path');
const { execFile } = require('child_process');

const LANGUAGES = ['python', 'csharp', 'typescript', 'typescriptreact', 'javascript', 'javascriptreact', 'sql', 'go', 'rust'];
const INSTALL_COMMAND = 'pip install -U softably-assay';
const MIN_ASSAY_VERSION = '1.3.0'; // first release with the live-checking language server
const CLI_TIMEOUT_MS = 10 * 60 * 1000;
const SEVERITY = { ERROR: 0, WARNING: 1, INFO: 2 }; // vscode.DiagnosticSeverity values

let client = null;
let output;
let statusItem;
let workspaceDiagnostics;
let testDiagnostics;

// ------------------------------------------------------------------ settings & processes

function setting(name, fallback) {
    const value = vscode.workspace.getConfiguration('assay').get(name);
    return value === undefined ? fallback : value;
}

function getPythonPath() {
    const configured = String(setting('pythonPath', '') || '').trim()
        || String(vscode.workspace.getConfiguration('astrix').get('pythonPath', '') || '').trim(); // older setting
    if (configured) return configured;
    return process.platform === 'win32' ? 'python' : 'python3';
}

function getWorkspaceRoot() {
    const folders = vscode.workspace.workspaceFolders;
    return folders && folders.length > 0 ? folders[0].uri.fsPath : undefined;
}

function run(args, cwd) {
    return new Promise((resolve) => {
        execFile(getPythonPath(), args, {
            cwd: cwd || getWorkspaceRoot(),
            timeout: CLI_TIMEOUT_MS,
            maxBuffer: 64 * 1024 * 1024,
            windowsHide: true,
            env: { ...process.env, PYTHONIOENCODING: 'utf-8' }
        }, (error, stdout, stderr) => {
            resolve({
                code: error ? (typeof error.code === 'number' ? error.code : -1) : 0,
                spawnError: error && typeof error.code === 'string' ? error : null,
                stdout: stdout || '',
                stderr: stderr || ''
            });
        });
    });
}

function runCli(args, cwd) {
    return run(['-m', 'astrix.cli.main', ...args], cwd);
}

function versionAtLeast(version, minimum) {
    const a = String(version).split('.').map((n) => parseInt(n, 10) || 0);
    const b = minimum.split('.').map((n) => parseInt(n, 10) || 0);
    for (let i = 0; i < Math.max(a.length, b.length); i++) {
        if ((a[i] || 0) !== (b[i] || 0)) return (a[i] || 0) > (b[i] || 0);
    }
    return true;
}

// Returns the installed Assay version, or null when the package is missing.
async function installedVersion() {
    const res = await run(['-c', 'import astrix, astrix.cli.lsp_server; print(astrix.__version__)']);
    return res.code === 0 ? res.stdout.trim() : null;
}

async function warnNotInstalled(version) {
    const copy = 'Copy install command';
    const settings = 'Set Python path';
    const text = version
        ? `Assay: this extension needs softably-assay ${MIN_ASSAY_VERSION} or newer; "${getPythonPath()}" has ${version}. ` +
          `Update it with "${INSTALL_COMMAND}".`
        : `Assay: the "softably-assay" package was not found for "${getPythonPath()}". ` +
          `Install it with "${INSTALL_COMMAND}", or set assay.pythonPath to the right interpreter.`;
    const choice = await vscode.window.showWarningMessage(text, copy, settings);
    if (choice === copy) await vscode.env.clipboard.writeText(INSTALL_COMMAND);
    if (choice === settings) vscode.commands.executeCommand('workbench.action.openSettings', 'assay.pythonPath');
}

function setStatus(state, detail) {
    const icons = { starting: '$(sync~spin)', running: '$(shield)', stopped: '$(circle-slash)', error: '$(warning)' };
    statusItem.text = `${icons[state] || '$(shield)'} Assay`;
    statusItem.tooltip = detail || `Softably Assay: ${state}`;
    statusItem.show();
}

// ------------------------------------------------------------------ language server

async function startClient(context) {
    const version = await installedVersion();
    if (!version || !versionAtLeast(version, MIN_ASSAY_VERSION)) {
        setStatus('error', version ? `softably-assay ${version} is too old (needs ${MIN_ASSAY_VERSION}+)` : 'softably-assay is not installed for this Python');
        warnNotInstalled(version);
        return;
    }
    output.appendLine(`[Assay] softably-assay ${version} with ${getPythonPath()}`);
    const { LanguageClient, TransportKind } = require('vscode-languageclient/node');
    const serverOptions = {
        command: getPythonPath(),
        args: ['-m', 'astrix.cli.lsp_server'],
        transport: TransportKind.stdio,
        options: { cwd: getWorkspaceRoot(), env: { ...process.env, PYTHONIOENCODING: 'utf-8' } }
    };
    const clientOptions = {
        documentSelector: LANGUAGES.flatMap((language) => [
            { scheme: 'file', language },
            { scheme: 'untitled', language }
        ]),
        outputChannel: output,
        initializationOptions: {
            debounceMs: Number(setting('debounceMs', 500)),
            scanSecrets: Boolean(setting('scanSecrets', true)),
            liveChecks: Boolean(setting('liveChecks', true))
        }
    };
    client = new LanguageClient('assay', 'Softably Assay', serverOptions, clientOptions);
    setStatus('starting');
    try {
        await client.start();
        setStatus('running', 'Softably Assay is checking open files. Click for the output.');
    } catch (err) {
        setStatus('error', `Assay language server failed: ${err.message}`);
        output.appendLine(`[Assay] language server failed to start: ${err.message}`);
        client = null;
    }
}

async function stopClient() {
    if (!client) return;
    const c = client;
    client = null;
    try { await c.stop(); } catch (_) { /* already gone */ }
    setStatus('stopped');
}

// ------------------------------------------------------------------ CLI results → Problems

function toDiagnostic(d) {
    const line = Math.max(0, (d.line || 1) - 1);
    const col = Math.max(0, (d.column || 1) - 1);
    const diag = new vscode.Diagnostic(new vscode.Range(line, col, line, col + 1), d.message,
        SEVERITY[d.severity] !== undefined ? SEVERITY[d.severity] : 0);
    diag.source = 'Softably Assay';
    diag.code = d.code;
    return diag;
}

function openPaths() {
    return new Set(vscode.workspace.textDocuments.filter((d) => d.uri.scheme === 'file').map((d) => path.normalize(d.uri.fsPath)));
}

function applyCheckReport(report, root) {
    workspaceDiagnostics.clear();
    const open = openPaths(); // open files already get live results from the language server
    for (const file of report.files || []) {
        const full = path.normalize(path.resolve(root, file.file));
        if (open.has(full) || !file.diagnostics || file.diagnostics.length === 0) continue;
        workspaceDiagnostics.set(vscode.Uri.file(full), file.diagnostics.map(toDiagnostic));
    }
}

function parseJson(text) {
    try { return JSON.parse(text); } catch (_) { return null; }
}

async function needRoot() {
    const root = getWorkspaceRoot();
    if (!root) vscode.window.showInformationMessage('Assay: open a folder first.');
    return root;
}

async function checkWorkspace() {
    const root = await needRoot();
    if (!root) return;
    const res = await vscode.window.withProgress(
        { location: vscode.ProgressLocation.Window, title: 'Assay: checking workspace' },
        () => runCli(['check', root, '--format', 'json']));
    const report = parseJson(res.stdout);
    if (res.spawnError || !report) {
        output.appendLine(res.stderr || (res.spawnError && res.spawnError.message) || res.stdout);
        vscode.window.showErrorMessage('Assay: the workspace check did not run. See the output for details.');
        return;
    }
    applyCheckReport(report, root);
    const s = report.summary;
    const msg = `Assay: ${s.files} file(s), ${s.errors} error(s), ${s.warnings} warning(s).`;
    if (s.passed) vscode.window.showInformationMessage(msg);
    else vscode.window.showWarningMessage(msg + ' See the Problems panel.');
}

function testFailureDiagnostics(run) {
    testDiagnostics.clear();
    const byFile = new Map();
    for (const f of run.failures || []) {
        if (!f.file || !f.line) continue;
        const full = path.resolve(run.root, f.file);
        const diag = new vscode.Diagnostic(new vscode.Range(f.line - 1, 0, f.line - 1, 1000),
            `${f.name}: ${f.message || 'test failed'}`, vscode.DiagnosticSeverity.Error);
        diag.source = 'Assay tests';
        if (!byFile.has(full)) byFile.set(full, []);
        byFile.get(full).push(diag);
    }
    for (const [file, diags] of byFile) testDiagnostics.set(vscode.Uri.file(file), diags);
}

async function runTests() {
    const editor = vscode.window.activeTextEditor;
    const target = editor && editor.document.uri.scheme === 'file' ? editor.document.uri.fsPath : getWorkspaceRoot();
    if (!target) return vscode.window.showInformationMessage('Assay: open a file or folder first.');
    const res = await vscode.window.withProgress(
        { location: vscode.ProgressLocation.Notification, title: 'Assay: running tests', cancellable: false },
        () => runCli(['run-tests', target, '--json']));
    const result = parseJson(res.stdout);
    if (!result) {
        output.appendLine(res.stderr || res.stdout);
        return vscode.window.showErrorMessage('Assay: the tests did not run. See the output for details.');
    }
    testFailureDiagnostics(result);
    output.appendLine(`\n[Assay] ${result.framework} in ${result.root}`);
    for (const f of result.failures || []) {
        output.appendLine(`  ✘ ${f.name}${f.file ? ` (${f.file}:${f.line || ''})` : ''}\n    ${f.message || ''}`);
    }
    if (result.output_tail) output.appendLine(result.output_tail);
    if (result.note) output.appendLine(result.note);
    if (result.framework === 'none') return vscode.window.showInformationMessage(`Assay: ${result.note}`);
    const counts = `${result.passed} passed, ${result.failed} failed${result.errors ? `, ${result.errors} error(s)` : ''}`;
    if (result.ok) vscode.window.showInformationMessage(`Assay tests (${result.framework}): ${counts}.`);
    else {
        vscode.window.showWarningMessage(`Assay tests (${result.framework}): ${counts}. Failures are in the Problems panel.`);
        output.show(true);
    }
}

async function writeAudit() {
    const root = await needRoot();
    if (!root) return;
    const file = path.join(root, 'assay-audit.md');
    const res = await vscode.window.withProgress(
        { location: vscode.ProgressLocation.Window, title: 'Assay: writing audit' },
        () => runCli(['check', root, '--format', 'json', '--audit', file]));
    if (res.spawnError || !parseJson(res.stdout)) {
        output.appendLine(res.stderr || res.stdout);
        return vscode.window.showErrorMessage('Assay: the audit was not written. See the output for details.');
    }
    const doc = await vscode.workspace.openTextDocument(file);
    await vscode.window.showTextDocument(doc, { preview: false });
}

// ------------------------------------------------------------------ activation

async function activate(context) {
    output = vscode.window.createOutputChannel('Softably Assay');
    statusItem = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 50);
    statusItem.command = 'assay.showOutput';
    workspaceDiagnostics = vscode.languages.createDiagnosticCollection('assay-workspace');
    testDiagnostics = vscode.languages.createDiagnosticCollection('assay-tests');
    context.subscriptions.push(output, statusItem, workspaceDiagnostics, testDiagnostics);

    context.subscriptions.push(
        vscode.commands.registerCommand('assay.checkWorkspace', checkWorkspace),
        vscode.commands.registerCommand('assay.runTests', runTests),
        vscode.commands.registerCommand('assay.writeAudit', writeAudit),
        vscode.commands.registerCommand('assay.showOutput', () => output.show(true)),
        vscode.commands.registerCommand('assay.restartServer', async () => {
            await stopClient();
            await startClient(context);
        }),
        // A file that opens gets live results; drop its workspace-check copy so nothing shows twice.
        vscode.workspace.onDidOpenTextDocument((doc) => workspaceDiagnostics.delete(doc.uri)),
        vscode.workspace.onDidChangeConfiguration(async (e) => {
            if (e.affectsConfiguration('assay') || e.affectsConfiguration('astrix.pythonPath')) {
                await stopClient();
                await startClient(context);
            }
        }),
        { dispose: () => { stopClient(); } }
    );

    await startClient(context);
}

function deactivate() {
    return stopClient();
}

module.exports = { activate, deactivate, _toDiagnostic: toDiagnostic, _applyCheckReport: applyCheckReport, _versionAtLeast: versionAtLeast };
