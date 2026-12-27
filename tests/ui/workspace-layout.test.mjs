import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { jsonResponse, key, until, workspace } from "./workspace-fixture.mjs";

const source = readFileSync(new URL("../../static/js/workspace.js", import.meta.url), "utf8");
const storageKey = "eqa.workspace.layout.7";

test("restores only valid saved panel preferences and bounds the divider sizes", (t) => {
    const {window, root, find} = workspace(t);
    window.localStorage.setItem(storageKey, JSON.stringify({
        explorer: false, assistant: "closed", panel: true, explorerWidth: 9000, tab: "results",
    }));
    window.eval(source);

    assert.equal(find("#ide-explorer").hidden, true);
    assert.equal(find("#ide-assistant").hidden, false);
    assert.equal(root.style.getPropertyValue("--explorer-width"), "300px");
    assert.equal(find("#ide-tabpanel-results").hidden, false);

    find('[data-activity="explorer"]').click();
    assert.equal(find("#ide-explorer").hidden, false);
    assert.equal(JSON.parse(window.localStorage.getItem(storageKey)).explorer, true);
});

test("updates divider width by keyboard and saves the new width", (t) => {
    const {window, root, find} = workspace(t);
    window.eval(source);
    const divider = find('[data-sash="explorer"]');

    key(window, divider, "ArrowRight");

    assert.equal(divider.getAttribute("aria-valuenow"), "244");
    assert.equal(root.style.getPropertyValue("--explorer-width"), "244px");
    assert.equal(JSON.parse(window.localStorage.getItem(storageKey)).explorerWidth, 244);
    key(window, divider, "End");
    assert.equal(divider.getAttribute("aria-valuenow"), "300");
});

test("mobile drawers close with Escape and preserve the desktop preferences", (t) => {
    const {window, root, find, narrow} = workspace(t, {mobile: true});
    window.eval(source);

    assert.equal(find("#ide-explorer").hidden, true);
    find('[data-activity="explorer"]').click();
    assert.equal(root.dataset.drawer, "explorer");
    assert.equal(find("[data-ide-center]").inert, true);
    find('[data-activity="assistant"]').click();
    assert.equal(find("#ide-explorer").hidden, true);
    assert.equal(find("#ide-assistant").hidden, false);
    key(window, find("#ide-assistant"), "Escape");

    assert.equal(find("[data-ide-center]").inert, false);
    assert.equal(find("#ide-assistant").hidden, true);
    assert.equal(window.localStorage.getItem(storageKey), null);
    narrow.matches = false;
    narrow.dispatchEvent(new window.Event("change"));
    assert.equal(find("#ide-explorer").hidden, false);
    assert.equal(find("#ide-assistant").hidden, false);
});

test("terminal tabs and maximize can be controlled by keyboard", (t) => {
    const {window, root, find} = workspace(t);
    window.eval(source);
    key(window, find("#ide-tab-terminal"), "ArrowRight");

    assert.equal(find("#ide-tab-output").getAttribute("aria-selected"), "true");
    assert.equal(find("#ide-tabpanel-terminal").hidden, true);
    assert.equal(find("#ide-tabpanel-output").hidden, false);
    key(window, root, "M", {code: "KeyM", altKey: true, shiftKey: true});
    assert.equal(find("#ide-editor").hidden, true);
    assert.equal(root.dataset.panelExpanded, "true");
    find("[data-expand-icon]").click();
    assert.equal(find("#ide-editor").hidden, false);
});

test("patches theme with CSRF and restores the previous choice on error", async (t) => {
    const {window, document, find} = workspace(t);
    const calls = [];
    window.fetch = async (url, init) => {
        calls.push({url, init});
        return jsonResponse({}, calls.length === 1 ? 200 : 403);
    };
    window.eval(source);

    const theme = find("#ide-theme");
    theme.value = "dark";
    theme.dispatchEvent(new window.Event("change"));
    await until(() => !theme.disabled);
    assert.equal(calls[0].init.method, "PATCH");
    assert.equal(calls[0].init.headers["X-CSRFToken"], "fixture-csrf");
    assert.deepEqual(JSON.parse(calls[0].init.body), {theme: "dark"});
    assert.equal(document.documentElement.dataset.theme, "dark");

    theme.value = "light";
    theme.dispatchEvent(new window.Event("change"));
    await until(() => !theme.disabled);
    assert.equal(theme.value, "dark");
    assert.equal(document.documentElement.dataset.theme, "dark");
    assert.match(find("[data-workspace-feedback]").textContent, /could not be saved/);
});
