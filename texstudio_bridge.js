/*
 * TeXstudio MCP bridge macro.
 *
 * Setup:
 *   Macros -> Edit Macros -> Add
 *     Name:    MCP Bridge
 *     Type:    Script
 *     Trigger: ?txs-start
 *     Enabled: checked
 *   Paste this whole file and restart TeXstudio.
 *
 * On first run TeXstudio asks for read/write/command privileges.
 * Choose "Yes, allow all calls it will ever make" (once per script hash).
 *
 * The script long-polls the local bridge daemon, executes one tool call,
 * posts the result, and repeats. It does not touch the AI chat or the
 * configured AI provider.
 */

var STATE_DIR = "/tmp/txs_bridge";
var JOB_FILE = STATE_DIR + "/job.json";

var stopped = false;
var lastJobId = "";

function schedule(ms) {
    // TeXstudio's setTimeout() splits on spaces and evaluates the second
    // token. The parentheses matter: "call check" only evaluates the
    // function object, while "call check()" actually invokes it.
    setTimeout("call check()", ms);
}

function stopBridge() {
    stopped = true;
}

function resolveEditor() {
    // currentEditor is focus-dependent: when the Cherry browser or another
    // window has focus, TeXstudio can return null even with a document open.
    // Fall back to the document manager's current editor.
    var ed = app.currentEditor;
    if (typeof ed === "function") ed = ed();
    if (ed) return ed;

    try {
        var view = resolveEditorView();
        if (view && view.editor) return view.editor;
    } catch (e) {}

    try {
        var doc = documentManager.currentDocument;
        if (doc && doc.editorView && doc.editorView.editor) return doc.editorView.editor;
    } catch (e) {}

    return null;
}

function resolveEditorView() {
    var view = app.currentEditorView;
    if (typeof view === "function") view = view();
    if (view) return view;

    try {
        var doc = documentManager.currentDocument;
        if (doc && doc.editorView) return doc.editorView;
    } catch (e) {}

    return null;
}

function requireEditor() {
    var ed = resolveEditor();
    if (!ed) throw new Error("no editor is open");
    return ed;
}

function checkLine(ed, line) {
    var count = ed.document().lineCount();
    if (typeof line !== "number" || line < 0 || line >= count) {
        throw new Error("line out of range: " + line + " (0.." + (count - 1) + ")");
    }
}

function execTool(name, args) {
    var a = args || {};

    if (name === "get_filename") {
        return app.getCurrentFileName();
    }

    if (name === "get_project_files") {
        var view = resolveEditorView();
        if (!view) return [];
        var files = view.document.includedFilesAndParent();
        var out = [];
        for (var i = 0; i < files.length; ++i) out.push(files[i]);
        return out;
    }

    if (name === "save") {
        // QEditor::save() is not Q_INVOKABLE; use TeXstudio's own action.
        var saveAction = app.getManagedAction("main/file/save");
        if (!saveAction) throw new Error("save action not found");
        saveAction.trigger();
        return "saved";
    }

    if (name === "compile") {
        var action = app.getManagedAction("main/tools/compile");
        if (!action) throw new Error("compile action not found");
        action.trigger();
        return "compile started";
    }

    var ed = requireEditor();

    if (name === "get_text") return ed.text();
    if (name === "get_selection") return ed.cursor.selectedText();

    if (name === "get_cursor_position") {
        var c = ed.cursor;
        return {
            line: c.lineNumber(),
            column: c.columnNumber(),
            anchorLine: c.anchorLineNumber(),
            anchorColumn: c.anchorColumnNumber()
        };
    }

    if (name === "get_number_lines") return ed.document().lineCount();

    if (name === "get_line_text") {
        checkLine(ed, a.line);
        return ed.text(a.line);
    }

    if (name === "get_line_length") {
        checkLine(ed, a.line);
        return ed.text(a.line).length;
    }

    if (name === "set_cursor") {
        checkLine(ed, a.line);
        var c1 = new QDocumentCursor(ed.document(), a.line, a.column || 0);
        ed.cursor = c1;
        return "ok";
    }

    if (name === "set_selection") {
        checkLine(ed, a.start_line);
        checkLine(ed, a.end_line);
        var endColumn = (a.end_column === undefined || a.end_column === null)
            ? ed.text(a.end_line).length
            : a.end_column;
        var c2 = new QDocumentCursor(ed.document(), a.start_line, a.start_column || 0);
        c2.moveTo(a.end_line, endColumn, cursorEnums.KeepAnchor);
        ed.cursor = c2;
        return "ok";
    }

    if (name === "replace_range") {
        checkLine(ed, a.start_line);
        checkLine(ed, a.end_line);
        var endCol = (a.end_column === undefined || a.end_column === null)
            ? ed.text(a.end_line).length
            : a.end_column;
        var range = new QDocumentCursor(ed.document(), a.start_line, a.start_column || 0);
        range.moveTo(a.end_line, endCol, cursorEnums.KeepAnchor);
        range.replaceSelectedText(String(a.text));
        try { ed.cursor = range; } catch (e) {}
        return "ok";
    }

    if (name === "insert_text") {
        checkLine(ed, a.line);
        var column = a.column || 0;
        var lineText = ed.text(a.line);
        if (column < 0 || column > lineText.length) {
            throw new Error("column out of range: " + column);
        }
        var c = new QDocumentCursor(ed.document(), a.line, column);
        c.insertText(String(a.text));
        try { ed.cursor = c; } catch (e) {}
        return "ok";
    }

    if (name === "replace_selected_text") {
        // QDocumentCursor::replaceSelectedText is Q_INVOKABLE and shares
        // the editor's cursor handle, so it edits the live document.
        ed.cursor.replaceSelectedText(String(a.text));
        return "ok";
    }

    throw new Error("unknown tool: " + name);
}

function check() {
    if (stopped) return;

    var raw = null;
    try {
        raw = readFile(JOB_FILE);
    } catch (e) {
        raw = null;
    }

    if (raw) {
        var job = null;
        try {
            job = JSON.parse(String(raw));
        } catch (e) {
            job = null;
        }

        if (job && job.id && job.id !== lastJobId) {
            var response = { id: job.id, result: null, error: null };
            if (job.deadline && Date.now() > job.deadline * 1000) {
                response.error = "call expired before execution";
            } else {
                try {
                    response.result = execTool(job.tool, job.args || {});
                } catch (e) {
                    response.error = String(e);
                }
            }

            var safeId = String(job.id).replace(/[^A-Za-z0-9_-]/g, "_");
            var resFile = STATE_DIR + "/res_" + safeId + ".json";
            try {
                writeFile(resFile, JSON.stringify(response));
                lastJobId = job.id;
            } catch (e) {
                // Retry on the next tick; do not mark this job as done.
            }
        }
    }

    schedule(100);
}

registerAsBackgroundScript("txs-mcp-bridge");
check();
