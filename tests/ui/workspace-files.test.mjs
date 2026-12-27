import assert from "node:assert/strict";
import test from "node:test";

import { bundleFixture, jsonResponse, until, workspace } from "./workspace-fixture.mjs";

const source = await bundleFixture("workspace-files.js", (path) => (
    path === "./workspace-editor.js"
        ? "export const createWorkspaceEditor = (...args) => globalThis.fixtureEditor(...args);"
        : ""
), "WorkspaceExplorerFixture");

function entry(path, kind = "file") {
    return {path, name: path.split("/").at(-1), kind};
}

function explorer(t, {reject = null} = {}) {
    const ui = workspace(t);
    const {window, find} = ui;
    const calls = [];
    const opened = [];
    const moved = [];
    const deleted = [];
    const entries = new Map([
        ["tests", entry("tests", "folder")],
        ["pages", entry("pages", "folder")],
        ["tests/login.spec.ts", entry("tests/login.spec.ts")],
        ["README <img>.md", entry("README <img>.md")],
    ]);
    window.fixtureEditor = () => ({
        open: async (path) => { opened.push(path); },
        movePath: (from, to) => moved.push([from, to]),
        removePath: (path) => deleted.push(path),
        refreshContext() {},
        isBusy: () => false,
        hasDirtyWithin: () => false,
    });
    window.fetch = async (url, options) => {
        const target = new URL(url);
        const method = options.method;
        const data = options.body ? JSON.parse(options.body) : undefined;
        calls.push({method, target, data, headers: options.headers});
        if (method === "GET") {
            if (target.pathname.endsWith("/search/")) {
                const query = target.searchParams.get("query").toLowerCase();
                return jsonResponse({entries: [...entries.values()].filter((item) => item.path.toLowerCase().includes(query))});
            }
            const path = target.searchParams.get("path");
            const children = [...entries.values()].filter((item) => (
                item.path.slice(0, Math.max(0, item.path.lastIndexOf("/"))) === path
            ));
            return jsonResponse({entries: children, truncated: false});
        }
        if (reject) return jsonResponse({error: {code: "entry_exists", message: reject}}, 409);
        if (method === "DELETE") {
            entries.delete(data.path);
            return jsonResponse({}, 204);
        }
        if (target.pathname.endsWith("/move/")) {
            const kind = entries.get(data.path).kind;
            entries.delete(data.path);
            const targetEntry = entry(data.destination, kind);
            entries.set(targetEntry.path, targetEntry);
            return jsonResponse(targetEntry);
        }
        const created = entry(data.path, data.kind);
        entries.set(created.path, created);
        return jsonResponse(created, 201);
    };
    window.eval(source);

    const row = (path) => [...find("[data-file-tree]").querySelectorAll("[data-entry-path]")]
        .find((item) => item.dataset.entryPath === path);
    async function idle() {
        await until(() => find("[data-file-tree]").getAttribute("aria-busy") === "false" &&
            !find("[data-file-dialog-submit]").disabled);
    }
    function apply(action, value) {
        find(`[data-file-action="${action}"]`).click();
        const form = find("[data-file-dialog-form]");
        if (value !== undefined) form.elements.path.value = value;
        form.dispatchEvent(new window.Event("submit", {bubbles: true, cancelable: true}));
    }
    return {...ui, calls, opened, moved, deleted, row, idle, apply};
}

test("lists nested entries, finds files by path, and opens selected files", async (t) => {
    const {window, find, row, idle, opened, calls} = explorer(t);
    await idle();

    assert.match(row("README <img>.md").textContent, /<img>/);
    assert.equal(find("[data-file-tree]").querySelector("img"), null);
    row("tests").click();
    await idle();
    assert.equal(row("tests").getAttribute("aria-expanded"), "true");
    row("tests/login.spec.ts").click();
    await until(() => opened.includes("tests/login.spec.ts"));
    const download = new URL(find("[data-file-selected-download]").href);
    assert.equal(download.pathname, "/api/projects/sample/files/download/");
    assert.equal(download.searchParams.get("path"), "tests/login.spec.ts");

    const form = find("[data-file-search-form]");
    form.elements.query.value = "LOGIN";
    form.dispatchEvent(new window.Event("submit", {bubbles: true, cancelable: true}));
    await idle();
    assert.equal(calls.at(-1).target.searchParams.get("query"), "LOGIN");
    assert.match(row("tests/login.spec.ts").textContent, /tests\/login\.spec\.ts/);
    assert.equal(row("pages"), undefined);
});

test("sends create, rename, move, and delete through the existing CSRF-protected API", async (t) => {
    const {row, idle, apply, calls, opened, moved, deleted} = explorer(t);
    await idle();
    row("tests").click();
    await idle();
    apply("new-file", "cart.spec.ts");
    await idle();

    assert.ok(row("tests/cart.spec.ts"));
    assert.ok(opened.includes("tests/cart.spec.ts"));
    apply("rename", "checkout.spec.ts");
    await idle();
    apply("move", "pages/checkout.spec.ts");
    await idle();
    apply("delete");
    await idle();

    assert.deepEqual(moved, [
        ["tests/cart.spec.ts", "tests/checkout.spec.ts"],
        ["tests/checkout.spec.ts", "pages/checkout.spec.ts"],
    ]);
    assert.deepEqual(deleted, ["pages/checkout.spec.ts"]);
    assert.equal(row("pages/checkout.spec.ts"), undefined);
    const writes = calls.filter((call) => call.method !== "GET");
    assert.deepEqual(writes.map((call) => call.method), ["POST", "POST", "POST", "DELETE"]);
    assert.ok(writes.every((call) => call.headers["X-CSRFToken"] === "fixture-csrf"));
    assert.deepEqual(writes[0].data, {path: "tests/cart.spec.ts", kind: "file"});
});

test("reports a rejected operation without closing the dialog or losing input", async (t) => {
    const {find, idle, apply} = explorer(t, {reject: "An entry with this name already exists."});
    await idle();

    apply("new-folder", "tests");
    await until(() => find("[data-file-dialog-error]").textContent.includes("already exists"));

    assert.equal(find("[data-file-dialog]").open, true);
    assert.equal(find("[data-file-dialog-form]").elements.path.value, "tests");
});
