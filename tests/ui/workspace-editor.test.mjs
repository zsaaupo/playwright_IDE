import assert from "node:assert/strict";
import test from "node:test";

import { bundleFixture, jsonResponse, key, until, workspace } from "./workspace-fixture.mjs";

const source = await bundleFixture("workspace-editor.js", (path) => {
    if (path.endsWith("/editor.api.js")) {
        return `const monaco = globalThis.fixtureMonaco;
            export const {editor, Uri, KeyCode, KeyMod} = monaco;`;
    }
    if (path.endsWith("/typescript/monaco.contribution.js")) {
        return `const languages = globalThis.fixtureLanguages;
            export const {javascriptDefaults, typescriptDefaults} = languages;
            export const ModuleKind = {ESNext: 99}, ModuleResolutionKind = {NodeJs: 2}, ScriptTarget = {ESNext: 99};`;
    }
    return "";
}, "WorkspaceEditorFixture");

function monacoFixture() {
    const viewer = {
        model: null,
        setModel(model) { this.model = model; },
        saveViewState: () => ({}),
        restoreViewState() {},
        updateOptions() {},
        focus() {},
    };
    const diff = {model: null, setModel(model) { this.model = model; }, focus() {}};
    const models = new Map();
    let created = 0;
    const monaco = {
        Uri: {from: ({path}) => ({toString: () => `file://${path}`})},
        KeyCode: {KeyI: 39},
        KeyMod: {CtrlCmd: 1 << 11},
        editor: {
            EndOfLinePreference: {TextDefined: 0},
            create: () => viewer,
            createDiffEditor: () => diff,
            setTheme() {},
            createModel(content, language, uri) {
                const name = uri ? uri.toString() : `memory:${++created}`;
                assert.equal(models.has(name), false, `Duplicate Monaco model: ${name}`);
                const listeners = [];
                let version = 1;
                const model = {
                    getValue: () => content,
                    getLanguageId: () => language,
                    getAlternativeVersionId: () => version,
                    onDidChangeContent: (listener) => listeners.push(listener),
                    setValue(value) {
                        content = value;
                        version++;
                        for (const listener of listeners) listener();
                    },
                    dispose: () => models.delete(name),
                };
                models.set(name, model);
                return model;
            },
        },
    };
    return {monaco, viewer, diff, models};
}

function languageFixture() {
    return {
        builtIns: [],
        sources: new Map(),
        setCompilerOptions() {},
        setDiagnosticsOptions() {},
        setEagerModelSync() {},
        setExtraLibs(libraries) { this.builtIns = libraries; },
        addExtraLib(content, uri) {
            this.sources.set(uri, content);
            return {dispose: () => this.sources.delete(uri)};
        },
    };
}

const firstPath = "pages/login.ts";
const secondPath = "tests/login.spec.ts";
const builtIn = {
    filePath: "file:///node_modules/@playwright/test/index.d.ts",
    content: "export declare const test: unknown;",
};
const preference = "eqa.workspace.tabs.7.sample";

function editorFixture(t, {restore, context = {files: [], limited: false}} = {}) {
    const ui = workspace(t, {timers: true});
    const {window} = ui;
    const {monaco, viewer, diff, models} = monacoFixture();
    const services = {javascriptDefaults: languageFixture(), typescriptDefaults: languageFixture()};
    const files = new Map([
        [firstPath, {path: firstPath, revision: "first-r1", content: "export const first = 1;"}],
        [secondPath, {path: secondPath, revision: "second-r1", content: "export const second = 2;"}],
    ]);
    const writes = [];
    window.fixtureMonaco = monaco;
    window.fixtureLanguages = services;
    window.fetch = async () => jsonResponse([builtIn]);
    if (restore) window.localStorage.setItem(preference, JSON.stringify(restore));
    window.eval(`${source}\nglobalThis.createFixtureEditor = WorkspaceEditorFixture.createWorkspaceEditor;`);
    const editor = window.createFixtureEditor(ui.root, {
        async read(path) {
            const file = files.get(path);
            if (!file) throw new Error("File removed");
            return {...file};
        },
        async write(data) {
            writes.push({...data});
            const file = files.get(data.path);
            if (file.revision !== data.revision) {
                throw Object.assign(new Error("The file changed."), {code: "edit_conflict"});
            }
            const saved = {path: data.path, content: data.content, revision: `saved-${writes.length}`};
            files.set(data.path, saved);
            return {...saved};
        },
        loadContext: async () => context,
        report() {},
    });
    const tab = (path) => [...ui.find("[data-editor-tabs]").querySelectorAll('[role="tab"]')]
        .find((candidate) => candidate.title === path);
    return {...ui, editor, viewer, diff, files, writes, tab, services, models};
}

test("saves just the active tab and keeps any other tab dirty", async (t) => {
    const {window, find, editor, viewer, writes, tab} = editorFixture(t);
    await editor.open(firstPath);
    viewer.model.setValue("first draft");
    await editor.open(secondPath);
    viewer.model.setValue("second draft");

    key(window, find("[data-monaco]"), "s", {ctrlKey: true});
    await until(() => find("[data-file-editor-feedback]").textContent === "Saved.");

    assert.deepEqual(writes, [{path: secondPath, content: "second draft", revision: "second-r1"}]);
    assert.equal(tab(firstPath).querySelector(".ide-tab-dirty").hidden, false);
    assert.equal(tab(secondPath).querySelector(".ide-tab-dirty").hidden, true);
    tab(firstPath).click();
    assert.equal(viewer.model.getValue(), "first draft");
});

test("restores tab order and selection while skipping missing files", async (t) => {
    const restore = {paths: [firstPath, "deleted.ts", secondPath], active: secondPath};
    const {window, find} = editorFixture(t, {restore});

    await until(() => find("[data-editor-tabs]").querySelector('[aria-selected="true"]')?.title === secondPath);
    await until(() => !JSON.parse(window.localStorage.getItem(preference)).paths.includes("deleted.ts"));

    assert.deepEqual(
        [...find("[data-editor-tabs]").querySelectorAll('[role="tab"]')].map((element) => element.title),
        [firstPath, secondPath],
    );
    assert.equal(JSON.parse(window.localStorage.getItem(preference)).active, secondPath);
});

test("opens comparison after a save conflict and keeps the draft against the reviewed revision", async (t) => {
    const {find, editor, viewer, diff, files, writes, tab} = editorFixture(t);
    await editor.open(firstPath);
    viewer.model.setValue("local draft");
    files.set(firstPath, {path: firstPath, revision: "first-r2", content: "someone else's save"});

    find("[data-file-save]").click();
    await until(() => !find("[data-editor-review]").hidden);

    assert.equal(diff.model.original.getValue(), "someone else's save");
    assert.equal(diff.model.modified.getValue(), "local draft");
    assert.deepEqual(writes[0], {path: firstPath, content: "local draft", revision: "first-r1"});
    find("[data-review-keep]").click();
    await until(() => !find("[data-file-save]").disabled);
    assert.equal(viewer.model.getValue(), "local draft");
    assert.equal(tab(firstPath).querySelector(".ide-tab-dirty").hidden, false);
    find("[data-file-save]").click();
    await until(() => find("[data-file-editor-feedback]").textContent === "Saved.");

    assert.deepEqual(writes[1], {path: firstPath, content: "local draft", revision: "first-r2"});
    assert.equal(find("[data-editor-review]").hidden, true);
});

test("using the saved comparison version clears the draft without sending a save", async (t) => {
    const {find, editor, viewer, files, writes, tab} = editorFixture(t);
    await editor.open(firstPath);
    viewer.model.setValue("unsaved");
    files.set(firstPath, {path: firstPath, revision: "first-r2", content: "new saved text"});

    find("[data-file-compare]").click();
    await until(() => !find("[data-editor-review]").hidden);
    find("[data-review-use]").click();

    assert.equal(viewer.model.getValue(), "new saved text");
    assert.equal(find("[data-file-save]").disabled, true);
    assert.equal(tab(firstPath).querySelector(".ide-tab-dirty").hidden, true);
    assert.deepEqual(writes, []);
});

test("moving a folder updates open tab paths and preserves drafts until deletion", async (t) => {
    const {editor, viewer, tab, models} = editorFixture(t);
    await editor.open(firstPath);
    viewer.model.setValue("preserve this draft");

    editor.movePath("pages", "objects");

    assert.equal(tab(firstPath), undefined);
    assert.ok(tab("objects/login.ts"));
    assert.equal(viewer.model.getValue(), "preserve this draft");
    assert.equal(editor.hasDirtyWithin("objects"), true);
    editor.removePath("objects");
    assert.equal(tab("objects/login.ts"), undefined);
    assert.equal(models.has("file:///workspace/objects/login.ts"), false);
    assert.equal(editor.hasDirtyWithin("objects"), false);
});

test("registers bundled types and workspace imports with both language services", async (t) => {
    const {editor, flushTimers, services, find} = editorFixture(t, {
        context: {files: [{path: "pages/helpers.ts", content: "export const helper = 1;"}], limited: true},
    });
    await editor.open(firstPath);
    flushTimers();
    await until(() => services.typescriptDefaults.sources.has("file:///workspace/pages/helpers.ts"));

    for (const service of Object.values(services)) {
        assert.equal(service.builtIns[0].filePath, builtIn.filePath);
        assert.equal(service.sources.get("file:///workspace/pages/helpers.ts"), "export const helper = 1;");
    }
    assert.match(find("[data-editor-language-status]").textContent, /outside the completion context/);
});
