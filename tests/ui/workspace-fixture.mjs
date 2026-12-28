import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";
import { JSDOM } from "jsdom";

const template = readFileSync(new URL("../../templates/projects/workspace.html", import.meta.url), "utf8");
const assistantTemplate = readFileSync(new URL("../../templates/projects/assistant.html", import.meta.url), "utf8");
const fileRoutes = {
    entries: "/api/projects/sample/files/",
    content: "/api/projects/sample/files/content/",
    "editor-context": "/api/projects/sample/files/editor-context/",
    move: "/api/projects/sample/files/move/",
    search: "/api/projects/sample/files/search/",
    download: "/api/projects/sample/files/download/",
};
function renderWorkspace(assistant) {
    return template.split("{% block content %}")[1].split("{% endblock %}")[0]
    .replace('{% include "projects/assistant.html" %}', assistant ? assistantTemplate : "")
    .replace(/\{%\s*url\s+'([^']+)'[^%]*%\}/g, (_, name) => (
        name === "projects_api:terminal-ticket" ? "/api/projects/sample/terminal-ticket/" :
            name === "projects_api:assistant:conversations" ? "/api/projects/sample/assistant/" :
            name.startsWith("projects_api:workspace_files:") ? fileRoutes[name.split(":").at(-1)] : "/test-route/"
    ))
    .replaceAll("{% csrf_token %}", '<input type="hidden" name="csrfmiddlewaretoken" value="fixture-csrf">')
    .replace(/\{%[^%]*%\}/g, "")
    .replace(/\{\{\s*user\.pk\s*\}\}/g, "7")
    .replace(/\{\{\s*project\.id\s*\}\}/g, "sample")
    .replace(/\{\{[^}]+\}\}/g, "Sample");
}

export function workspace(t, {mobile = false, timers = false, assistant = false} = {}) {
    const markup = renderWorkspace(assistant);
    const dom = new JSDOM(`<!doctype html><html data-theme="system"><body>${markup}</body></html>`, {
        url: "https://eqa.test/projects/sample/workspace/",
        runScripts: "outside-only",
    });
    const {window} = dom;
    const {document} = window;
    const root = document.querySelector("[data-workspace]");
    const find = (selector) => root.querySelector(selector);
    const narrow = new window.EventTarget();
    narrow.matches = mobile;
    const dark = new window.EventTarget();
    dark.matches = false;
    window.matchMedia = (query) => query.includes("max-width") ? narrow : dark;
    Object.defineProperty(find("[data-ide-body]"), "clientWidth", {value: 1000});
    Object.defineProperty(find("[data-ide-center]"), "clientHeight", {value: 600});
    find("#ide-theme").value = "system";
    const dialog = find("[data-file-dialog]");
    dialog.showModal = () => { dialog.setAttribute("open", ""); };
    dialog.close = () => { dialog.removeAttribute("open"); };
    const scheduled = new Map();
    if (timers) {
        let id = 0;
        window.setTimeout = (callback) => { scheduled.set(++id, callback); return id; };
        window.clearTimeout = (timer) => scheduled.delete(timer);
    }
    t.after(() => window.close());
    return {
        window, document, root, find, narrow,
        flushTimers() {
            const pending = [...scheduled.values()];
            scheduled.clear();
            for (const callback of pending) callback();
        },
    };
}

export async function bundleFixture(entry, replacements, globalName) {
    const result = await build({
        entryPoints: [fileURLToPath(new URL(`../../static/js/${entry}`, import.meta.url))],
        platform: "browser",
        format: "iife",
        globalName,
        bundle: true,
        write: false,
        define: {"import.meta.url": JSON.stringify("https://eqa.test/static/vendor/monaco/workspace-files.js")},
        plugins: [{
            name: "workspace-fixture-dependencies",
            setup(builder) {
                builder.onResolve({filter: /^(monaco-editor\/|@xterm\/|\.\/workspace-editor\.js$)/}, ({path}) => ({
                    path, namespace: "fixture",
                }));
                builder.onLoad({filter: /.*/, namespace: "fixture"}, ({path}) => ({
                    contents: replacements(path) || "",
                    loader: "js",
                }));
            },
        }],
    });
    return result.outputFiles[0].text;
}

export async function until(predicate, message = "The UI did not reach the expected state.") {
    for (let attempt = 0; attempt < 100; attempt++) {
        if (predicate()) return;
        await Promise.resolve();
    }
    throw new Error(message);
}

export function jsonResponse(payload, status = 200) {
    return {status, ok: status >= 200 && status < 300, json: async () => payload};
}

export function key(window, target, value, options = {}) {
    target.dispatchEvent(new window.KeyboardEvent("keydown", {key: value, bubbles: true, cancelable: true, ...options}));
}
