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
 * The script polls /tmp/txs_bridge/job.json, executes one tool call,
 * writes res_<id>.json, and repeats. It does not touch the AI chat or the
 * configured AI provider.
 *
 * Cursor access on TeXstudio 4.x (QJSEngine):
 *   `ed.cursor` is a QVariant, so calling lineNumber()/moveTo() on it fails,
 *   and `ed.cursor = c` throws "Cannot assign QObject* to QDocumentCursor".
 *   `new QDocumentCursor(ed.cursor)` unwraps it into a real cursor object.
 *   To assign a cursor back, use QDocument::cursor(line, column[, lineTo,
 *   columnTo]), which returns a by-value cursor (QVariant) that QJSEngine
 *   can write to ed.cursor.
 *
 * Do NOT use the script's global `cursor` from a background timer:
 *   TeXstudio constructs it from a stack-local object in scriptengine::run(),
 *   so it dangles after run() returns (using it crashes TeXstudio).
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
    // currentEditor is focus-dependent: when the browser or another window
    // has focus, TeXstudio can return null even with a document open.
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

// A snapshot of the editor's current cursor as a real QDocumentCursor object
// whose Q_INVOKABLE methods can be called.
function editorCursor(ed) {
    try {
        var copy = new QDocumentCursor(ed.cursor);
        if (copy && typeof copy.lineNumber === "function") {
            var line = copy.lineNumber();
            if (typeof line === "number" && line >= 0) return copy;
        }
    } catch (e) {}

    throw new Error("cannot access the editor cursor (TeXstudio 4.x script API)");
}

// Write a cursor back to the editor. QJSEngine cannot assign a JS
// QDocumentCursor wrapper to the by-value QEditor.cursor property, but
// QDocument::cursor() returns a cursor by value (QVariant), which works.
function writeEditorCursor(ed, c) {
    var line = c.lineNumber();
    var column = c.columnNumber();
    if (c.hasSelection()) {
        ed.cursor = ed.document().cursor(c.anchorLineNumber(), c.anchorColumnNumber(),
                                         line, column);
    } else {
        ed.cursor = ed.document().cursor(line, column);
    }
}

function checkLine(ed, line) {
    var count = ed.document().lineCount();
    if (typeof line !== "number" || line < 0 || line >= count) {
        throw new Error("line out of range: " + line + " (0.." + (count - 1) + ")");
    }
}

function endColumnFor(ed, line, endColumn) {
    return (endColumn === undefined || endColumn === null)
        ? ed.text(line).length
        : endColumn;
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
    if (name === "get_selection") return editorCursor(ed).selectedText();

    if (name === "get_cursor_position") {
        var cur = editorCursor(ed);
        return {
            line: cur.lineNumber(),
            column: cur.columnNumber(),
            anchorLine: cur.anchorLineNumber(),
            anchorColumn: cur.anchorColumnNumber()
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
        var move = editorCursor(ed);
        move.moveTo(a.line, a.column || 0);
        writeEditorCursor(ed, move);
        return "ok";
    }

    if (name === "set_selection") {
        checkLine(ed, a.start_line);
        checkLine(ed, a.end_line);
        var select = editorCursor(ed);
        select.select(a.start_line, a.start_column || 0,
                      a.end_line, endColumnFor(ed, a.end_line, a.end_column));
        writeEditorCursor(ed, select);
        return "ok";
    }

    if (name === "replace_selected_text") {
        var replace = editorCursor(ed);
        replace.replaceSelectedText(String(a.text));
        writeEditorCursor(ed, replace);
        return "ok";
    }

    if (name === "insert_text") {
        checkLine(ed, a.line);
        var column = a.column || 0;
        var lineText = ed.text(a.line);
        if (column < 0 || column > lineText.length) {
            throw new Error("column out of range: " + column);
        }
        var insertCursor = new QDocumentCursor(ed.document(), a.line, column);
        insertCursor.insertText(String(a.text));
        writeEditorCursor(ed, insertCursor);
        return "ok";
    }

    if (name === "replace_range") {
        checkLine(ed, a.start_line);
        checkLine(ed, a.end_line);
        var range = new QDocumentCursor(ed.document(), a.start_line, a.start_column || 0);
        range.moveTo(a.end_line, endColumnFor(ed, a.end_line, a.end_column),
                     cursorEnums.KeepAnchor);
        range.replaceSelectedText(String(a.text));
        writeEditorCursor(ed, range);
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
