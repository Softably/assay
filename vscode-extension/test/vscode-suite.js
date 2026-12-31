// Runs inside a real VS Code (extension test host). Started by test/run-vscode.ps1-style command:
//   code --extensionDevelopmentPath=<ext> --extensionTestsPath=<ext>/test/vscode-suite.js <folder>
const vscode = require('vscode');
const fs = require('fs');
const path = require('path');

function waitFor(fn, ms) {
    return new Promise((resolve, reject) => {
        const start = Date.now();
        const tick = () => {
            const v = fn();
            if (v) return resolve(v);
            if (Date.now() - start > ms) return reject(new Error('timed out'));
            setTimeout(tick, 200);
        };
        tick();
    });
}

exports.run = async function () {
    const log = [];
    const resultFile = process.env.ASSAY_VSCODE_RESULT;
    try {
        const root = vscode.workspace.workspaceFolders[0].uri.fsPath;
        const file = path.join(root, 'app.py');
        const doc = await vscode.workspace.openTextDocument(file);
        await vscode.window.showTextDocument(doc);
        const ext = vscode.extensions.all.find((e) => e.packageJSON.displayName === 'Softably Assay');
        if (!ext) throw new Error('extension not found');
        await ext.activate();
        log.push('activated');

        const first = await waitFor(() => {
            const d = vscode.languages.getDiagnostics(doc.uri).filter((x) => x.source === 'Softably Assay');
            return d.length ? d : null;
        }, 60000);
        log.push('open: ' + first.map((d) => `${d.code}@${d.range.start.line}:${d.range.start.character}`).join(','));

        const editor = vscode.window.activeTextEditor;
        await editor.edit((b) => b.insert(new vscode.Position(0, 0), 'missing_name = 1\n'));
        await waitFor(() => vscode.languages.getDiagnostics(doc.uri).filter((x) => x.source === 'Softably Assay').length === 0 ? true : null, 30000);
        log.push('live edit cleared the error');

        const cmds = await vscode.commands.getCommands(true);
        for (const c of ['assay.checkWorkspace', 'assay.runTests', 'assay.writeAudit', 'assay.restartServer']) {
            if (!cmds.includes(c)) throw new Error('missing command ' + c);
        }
        log.push('commands registered');
        fs.writeFileSync(resultFile, JSON.stringify({ ok: true, log }, null, 2));
    } catch (err) {
        fs.writeFileSync(resultFile, JSON.stringify({ ok: false, log, error: String(err && err.stack || err) }, null, 2));
        throw err;
    }
};
