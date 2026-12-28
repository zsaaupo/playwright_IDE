import * as monaco from "monaco-editor/esm/vs/editor/editor.api.js";
import "monaco-editor/esm/vs/editor/editor.all.js";
import "monaco-editor/esm/vs/basic-languages/typescript/typescript.contribution.js";
import "monaco-editor/esm/vs/basic-languages/javascript/javascript.contribution.js";
import "monaco-editor/esm/vs/basic-languages/markdown/markdown.contribution.js";
import "monaco-editor/esm/vs/language/json/monaco.contribution.js";
import {
    javascriptDefaults, typescriptDefaults, ModuleKind, ModuleResolutionKind, ScriptTarget,
} from "monaco-editor/esm/vs/language/typescript/monaco.contribution.js";

const workers = {
    javascript: "typescript.worker.js",
    typescript: "typescript.worker.js",
    json: "json.worker.js",
};
globalThis.MonacoEnvironment = {
    getWorker(_id, label) {
        return new Worker(new URL(workers[label] || "editor.worker.js", import.meta.url), {type: "module", name: label});
    },
};

const languageServices = [typescriptDefaults, javascriptDefaults];
const formatLabels = {
    hex: "Hex editor. Enter two hexadecimal digits per byte.",
    "utf-16le": "UTF-16 LE",
    "utf-16be": "UTF-16 BE",
};
for (const service of languageServices) {
    service.setCompilerOptions({
        allowJs: true,
        allowNonTsExtensions: true,
        checkJs: service === javascriptDefaults,
        esModuleInterop: true,
        module: ModuleKind.ESNext,
        moduleResolution: ModuleResolutionKind.NodeJs,
        noEmit: true,
        resolveJsonModule: true,
        skipLibCheck: true,
        target: ScriptTarget.ESNext,
        types: ["node"],
    });
    service.setDiagnosticsOptions({noSemanticValidation: false, noSyntaxValidation: false});
    service.setEagerModelSync(true);
}

function uriFor(path) {
    return monaco.Uri.from({scheme: "file", path: `/workspace/${path}`});
}

function languageFor(path, encoding) {
    if (encoding === "hex") return "plaintext";
    const extension = path.split(".").pop().toLowerCase();
    if (["ts", "tsx", "mts", "cts"].includes(extension)) return "typescript";
    if (["js", "jsx", "mjs", "cjs"].includes(extension)) return "javascript";
    if (extension === "json" || extension === "jsonc") return "json";
    if (extension === "md" || extension === "markdown") return "markdown";
    return "plaintext";
}

function modelText(model) {
    return model.getValue(monaco.editor.EndOfLinePreference.TextDefined, true);
}

function dirty(document) {
    return document.savedVersion !== null
        ? document.model.getAlternativeVersionId() !== document.savedVersion
        : modelText(document.model) !== document.baseline || document.encoding !== document.baselineEncoding;
}

function inside(path, ancestor) {
    return path === ancestor || path.startsWith(`${ancestor}/`);
}

function libraryUri(path) {
    return uriFor(path).toString(true);
}

export function createWorkspaceEditor(root, {read, write, loadContext, report}) {
    const find = (selector) => root.querySelector(selector);
    const host = find("[data-monaco]");
    const frame = find("[data-file-editor]");
    const empty = find("[data-file-editor-empty]");
    const actions = find("[data-file-editor-actions]");
    const title = find("[data-current-file]");
    const feedback = find("[data-file-editor-feedback]");
    const languageFeedback = find("[data-editor-language-status]");
    const tabList = find("[data-editor-tabs]");
    const saveButton = find("[data-file-save]");
    const compareButton = find("[data-file-compare]");
    const reviewArea = find("[data-editor-review]");
    const reviewTitle = find("[data-review-title]");
    const tabKey = `eqa.workspace.tabs.${root.dataset.user}.${root.dataset.project}`;
    const documents = [];
    const pending = new Map();
    const sourceLibraries = new Map();
    let active = null;
    let review = null;
    let editor = null;
    let diff = null;
    let tabNumber = 0;
    let activation = 0;
    let restoring = false;
    let types = null;
    let contextTimer;
    let contextGeneration = 0;
    let typesUnavailable = false;
    let contextNotice = "";

    function showTheme() {
        const choice = document.documentElement.dataset.theme;
        const dark = choice === "dark" || (choice === "system" && darkSystem.matches);
        monaco.editor.setTheme(dark ? "vs-dark" : "vs");
    }

    const darkSystem = window.matchMedia("(prefers-color-scheme: dark)");
    darkSystem.addEventListener("change", showTheme);
    new MutationObserver(showTheme).observe(document.documentElement, {attributeFilter: ["data-theme"]});
    showTheme();

    function getEditor() {
        if (!editor) {
            editor = monaco.editor.create(host, {
                model: null,
                ariaLabel: "Workspace code editor",
                automaticLayout: true,
                bracketPairColorization: {enabled: true},
                fixedOverflowWidgets: true,
                fontFamily: '"Cascadia Code", Consolas, monospace',
                minimap: {enabled: false},
                scrollBeyondLastLine: false,
                tabSize: 2,
            });
            if (editor.addAction && find("[data-editor-ask]")) installAI(editor);
        }
        return editor;
    }

    function installAI(current) {
        function ask() {
            if (!active || review || active.encoding === "hex") return;
            if (dirty(active)) {
                feedback.textContent = "Save this file before asking the agent about it.";
                return;
            }
            const range = current.getSelection();
            const detail = {path: active.path};
            if (range && !range.isEmpty()) {
                detail.label = active.path + " lines " + range.startLineNumber + "–" + range.endLineNumber;
            }
            root.dispatchEvent(new CustomEvent("workspace-ask", {detail}));
        }
        current.addAction({id: "eqa.ask", label: "Ask agent", keybindings: [monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyI], run: ask});
        find("[data-editor-ask]").addEventListener("click", ask);
    }

    function persistTabs() {
        if (restoring) return;
        try {
            const paths = documents.slice(-24).map((item) => item.path);
            if (active && !paths.includes(active.path)) paths.splice(0, 1, active.path);
            localStorage.setItem(tabKey, JSON.stringify({
                paths,
                active: active?.path,
            }));
        } catch {
            // Each tab remains usable if this browser blocks local storage.
        }
    }

    function warnOnLeave(event) {
        event.preventDefault();
        event.returnValue = "";
    }

    function render() {
        frame.hidden = !active;
        actions.hidden = !active;
        empty.hidden = Boolean(active);
        tabList.hidden = documents.length === 0;
        title.textContent = active?.path || "Editor";
        title.title = active?.path || "";
        saveButton.disabled = !active || active.saving || Boolean(review) || !dirty(active);
        compareButton.disabled = !active || active.saving || active.comparing || Boolean(review);
        feedback.textContent = [formatLabels[active?.encoding], active?.notice].filter(Boolean).join(" ");
        host.hidden = Boolean(review);
        reviewArea.hidden = !review;
        for (const item of documents) {
            const selected = item === active;
            item.button.setAttribute("aria-selected", selected);
            item.button.tabIndex = selected ? 0 : -1;
            item.marker.hidden = !dirty(item);
        }
        if (active) frame.setAttribute("aria-labelledby", active.button.id);
        else frame.removeAttribute("aria-labelledby");
        if (documents.some(dirty)) window.addEventListener("beforeunload", warnOnLeave);
        else window.removeEventListener("beforeunload", warnOnLeave);
    }

    function reveal() {
        if (find("[data-ide-center]").inert) find("#ide-explorer [data-drawer-close]").click();
        if (find("#ide-editor").hidden) find("[data-expand-icon]").click();
    }

    function closeReview() {
        if (!review) return;
        diff.setModel(null);
        review.original.dispose();
        review = null;
    }

    function updateWrap(item) {
        const wrap = item.encoding !== "hex" && ["markdown", "plaintext"].includes(item.model.getLanguageId());
        editor.updateOptions({wordWrap: wrap ? "on" : "off"});
    }

    function activate(item, focus = false) {
        if (active !== item) {
            if (active && editor) active.viewState = editor.saveViewState();
            closeReview();
            active = item;
            if (item || editor) getEditor().setModel(item?.model || null);
            if (item?.viewState) editor.restoreViewState(item.viewState);
            if (item) updateWrap(item);
        }
        render();
        if (item && focus) {
            reveal();
            if (review) diff.focus();
            else editor.focus();
        }
        persistTabs();
    }

    function labelTab(item) {
        const name = item.path.split("/").at(-1);
        item.label.textContent = name;
        item.button.title = item.path;
        item.close.setAttribute("aria-label", `Close ${item.path}`);
    }

    function bindModel(item, content) {
        const originalPath = uriFor(item.path);
        item.model = monaco.editor.createModel(content, languageFor(item.path, item.encoding), originalPath);
        item.model.onDidChangeContent(render);
    }

    function applySavedContent(item, file) {
        if (item.encoding !== file.encoding) {
            item.encoding = file.encoding;
            monaco.editor.setModelLanguage(item.model, languageFor(item.path, item.encoding));
            if (item === active) updateWrap(item);
        }
        item.model.setValue(file.content);
    }

    function createTab(file) {
        const item = {path: file.path, revision: file.revision, encoding: file.encoding, notice: "", viewState: null};
        item.element = document.createElement("div");
        item.element.className = "ide-editor-tab";
        item.element.setAttribute("role", "presentation");
        item.button = document.createElement("button");
        item.button.type = "button";
        item.button.id = `ide-document-${++tabNumber}`;
        item.button.setAttribute("role", "tab");
        item.button.setAttribute("aria-controls", frame.id);
        item.label = document.createElement("span");
        item.marker = document.createElement("span");
        item.marker.textContent = "•";
        item.marker.className = "ide-tab-dirty";
        item.marker.title = "Unsaved changes";
        item.button.append(item.label, item.marker);
        item.close = document.createElement("button");
        item.close.type = "button";
        item.close.className = "ide-editor-tab-close";
        item.close.textContent = "×";
        item.close.tabIndex = -1;
        item.close.addEventListener("click", () => closeTab(item));
        item.button.addEventListener("click", () => {
            activation++;
            activate(item, true);
        });
        item.element.append(item.button, item.close);
        labelTab(item);
        bindModel(item, file.content);
        item.baseline = modelText(item.model);
        item.baselineEncoding = item.encoding;
        item.savedVersion = item.model.getAlternativeVersionId();
        documents.push(item);
        tabList.append(item.element);
        render();
        return item;
    }

    function closeTab(item, discard = false) {
        if (item.saving || item.comparing) return;
        if (!discard && dirty(item) && !window.confirm(`Discard unsaved edits to ${item.path}?`)) return;
        const index = documents.indexOf(item);
        const focusWasInside = item.element.contains(document.activeElement);
        documents.splice(index, 1);
        item.element.remove();
        if (item === active) {
            activation++;
            const next = documents[Math.min(index, documents.length - 1)] || null;
            activate(next);
            if (next && focusWasInside) next.button.focus();
        }
        item.model.dispose();
        render();
        persistTabs();
    }

    function load(path) {
        const existing = documents.find((item) => item.path === path);
        if (existing) return Promise.resolve(existing);
        if (!pending.has(path)) {
            const promise = read(path)
                .then((file) => documents.find((item) => item.path === file.path) || createTab(file))
                .finally(() => pending.delete(path));
            pending.set(path, promise);
        }
        return pending.get(path);
    }

    async function open(path) {
        const requested = ++activation;
        try {
            const item = await load(path);
            if (activation === requested) {
                activate(item, true);
                report("");
            }
            ensureContext();
        } catch (error) {
            if (activation === requested) report(error.message);
        }
    }

    async function restore() {
        let previous;
        try {
            previous = JSON.parse(localStorage.getItem(tabKey));
        } catch {
            return;
        }
        if (!Array.isArray(previous?.paths)) return;
        restoring = true;
        try {
            const paths = previous.paths.filter((path) => typeof path === "string").slice(-24);
            for (const path of paths) {
                const item = await load(path).catch(() => null);
                if (!active && item && path === previous.active) activate(item);
            }
            if (!active && documents.length) activate(documents[0]);
            if (active) ensureContext();
        } finally {
            restoring = false;
            persistTabs();
        }
    }

    function showReview(item, latest, conflict) {
        closeReview();
        if (!diff) {
            diff = monaco.editor.createDiffEditor(find("[data-monaco-diff]"), {
                readOnly: true, originalEditable: false, automaticLayout: true,
                renderSideBySide: true, renderOverviewRuler: false, minimap: {enabled: false},
            });
        }
        const original = monaco.editor.createModel(latest.content, languageFor(item.path, latest.encoding));
        review = {document: item, latest, original};
        reviewTitle.textContent = conflict ? "Latest saved file and your draft" : "Saved file and your draft";
        diff.setModel({original, modified: item.model});
        render();
    }

    async function compare(item, conflict = false) {
        if (item.comparing) return;
        item.comparing = true;
        render();
        try {
            const latest = await read(item.path);
            if (item !== active) {
                item.notice = "The saved file changed. Use Compare to review it.";
                return;
            }
            if (latest.content === modelText(item.model) && latest.encoding === item.encoding) {
                item.revision = latest.revision;
                item.baseline = latest.content;
                item.baselineEncoding = latest.encoding;
                item.savedVersion = item.model.getAlternativeVersionId();
                item.notice = "The editor matches the saved file.";
            } else {
                item.notice = conflict ? "The file changed while you were editing." : "";
                showReview(item, latest, conflict);
            }
        } catch (error) {
            item.notice = conflict ? `Save conflict. ${error.message}` : error.message;
        } finally {
            item.comparing = false;
            render();
        }
    }

    function resolveReview(useLatest) {
        if (!review) return;
        const {document: item, latest, original} = review;
        const baseline = modelText(original);
        closeReview();
        if (useLatest) applySavedContent(item, latest);
        item.baseline = baseline;
        item.baselineEncoding = latest.encoding;
        item.revision = latest.revision;
        item.savedVersion = modelText(item.model) === baseline && item.encoding === latest.encoding
            ? item.model.getAlternativeVersionId() : null;
        item.notice = useLatest ? "Loaded the saved version." : "Kept your draft. Save to apply it.";
        render();
        editor.focus();
    }

    async function save() {
        const item = active;
        if (!item || item.saving || item.comparing || !dirty(item)) return;
        if (review) {
            item.notice = "Finish reviewing the changes before saving.";
            render();
            return;
        }
        const version = item.model.getAlternativeVersionId();
        const content = modelText(item.model);
        item.saving = true;
        item.notice = "Saving…";
        render();
        try {
            const data = {path: item.path, content, revision: item.revision};
            if (item.encoding) data.encoding = item.encoding;
            const saved = await write(data);
            item.revision = saved.revision;
            item.baseline = content;
            item.baselineEncoding = item.encoding;
            item.savedVersion = version;
            item.notice = "Saved.";
            refreshContext();
        } catch (error) {
            item.notice = error.message;
            if (error.code === "edit_conflict" && item === active) await compare(item, true);
        } finally {
            item.saving = false;
            render();
        }
    }

    function movePath(from, to) {
        for (const item of documents) {
            if (!inside(item.path, from)) continue;
            const content = modelText(item.model);
            const wasDirty = dirty(item);
            const wasActive = item === active;
            if (wasActive) {
                closeReview();
                item.viewState = editor.saveViewState();
                editor.setModel(null);
            }
            item.model.dispose();
            item.path = to + item.path.slice(from.length);
            bindModel(item, content);
            item.savedVersion = wasDirty ? null : item.model.getAlternativeVersionId();
            labelTab(item);
            if (wasActive) {
                active = null;
                activate(item);
            }
        }
        persistTabs();
        refreshContext();
    }

    function removePath(path) {
        for (const item of documents.slice()) {
            if (inside(item.path, path)) closeTab(item, true);
        }
        refreshContext();
    }

    async function refreshSavedPath(path) {
        refreshContext();
        const item = documents.find((entry) => entry.path === path);
        if (!item) return;
        const revision = item.revision;
        try {
            const latest = await read(path);
            if (!documents.includes(item) || item.path !== path || item.revision !== revision) return;
            if (item.saving || item.comparing || dirty(item) || review?.document === item) {
                item.notice = "The agent changed the saved file. Use Compare to review your draft.";
            } else if (latest.revision !== revision) {
                applySavedContent(item, latest);
                item.baseline = modelText(item.model);
                item.baselineEncoding = latest.encoding;
                item.revision = latest.revision;
                item.savedVersion = item.model.getAlternativeVersionId();
                item.notice = "Loaded the saved agent change.";
            }
        } catch (error) {
            if (documents.includes(item)) item.notice = error.message;
        }
        render();
    }

    function showLanguageFeedback() {
        languageFeedback.textContent = [
            typesUnavailable ? "Playwright types unavailable." : "",
            contextNotice,
        ].filter(Boolean).join(" ");
    }

    function ensureContext() {
        if (types) return;
        types = fetch(new URL("playwright-types.json", import.meta.url), {credentials: "same-origin"})
            .then((response) => {
                if (!response.ok) throw new Error("Type declarations unavailable");
                return response.json();
            })
            .then((libraries) => {
                for (const service of languageServices) service.setExtraLibs(libraries);
            })
            .catch(() => {
                typesUnavailable = true;
                showLanguageFeedback();
            });
        refreshContext();
    }

    function applySources(files) {
        const latest = new Map(files.map((file) => [libraryUri(file.path), file.content]));
        for (const [uri, source] of sourceLibraries) {
            if (!latest.has(uri) || latest.get(uri) !== source.content) {
                for (const resource of source.resources) resource.dispose();
                sourceLibraries.delete(uri);
            }
        }
        for (const [uri, content] of latest) {
            if (sourceLibraries.has(uri)) continue;
            const resources = languageServices.map((service) => service.addExtraLib(content, uri));
            sourceLibraries.set(uri, {content, resources});
        }
    }

    function refreshContext() {
        if (!types) return;
        window.clearTimeout(contextTimer);
        const generation = ++contextGeneration;
        contextTimer = window.setTimeout(async () => {
            try {
                const [, context] = await Promise.all([types, loadContext()]);
                if (generation !== contextGeneration) return;
                applySources(context.files);
                contextNotice = context.limited ? "Some project files are outside the completion context." : "";
            } catch {
                if (generation !== contextGeneration) return;
                contextNotice = "Workspace imports could not be refreshed.";
            }
            showLanguageFeedback();
        }, 160);
    }

    tabList.addEventListener("keydown", (event) => {
        const index = documents.findIndex((item) => item.button === event.target);
        if (index < 0) return;
        const keys = ["ArrowLeft", "ArrowRight", "Home", "End", "Delete"];
        if (!keys.includes(event.key)) return;
        event.preventDefault();
        if (event.key === "Delete") {
            closeTab(documents[index]);
            return;
        }
        const offset = event.key === "ArrowLeft" ? -1 : 1;
        const next = event.key === "Home" ? 0 : event.key === "End" ? documents.length - 1 : (index + offset + documents.length) % documents.length;
        activation++;
        activate(documents[next]);
        documents[next].button.focus();
    });

    saveButton.addEventListener("click", save);
    compareButton.addEventListener("click", () => {
        if (active) compare(active);
    });
    find("[data-review-close]").addEventListener("click", () => {
        closeReview();
        render();
        editor.focus();
    });
    find("[data-review-keep]").addEventListener("click", () => resolveReview(false));
    find("[data-review-use]").addEventListener("click", () => resolveReview(true));
    document.addEventListener("keydown", (event) => {
        if (active && !root.querySelector("dialog[open]") &&
            (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
            event.preventDefault();
            event.stopPropagation();
            save();
        }
    }, true);

    restore();
    return {
        open, movePath, removePath, refreshContext, refreshSavedPath,
        isBusy: () => pending.size > 0 || documents.some((item) => item.saving || item.comparing),
        hasDirtyWithin: (path) => documents.some((item) => inside(item.path, path) && dirty(item)),
    };
}
