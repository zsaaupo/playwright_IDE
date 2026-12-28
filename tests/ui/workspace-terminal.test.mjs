import assert from "node:assert/strict";
import test from "node:test";

import { bundleFixture, jsonResponse, until, workspace } from "./workspace-fixture.mjs";

const source = await bundleFixture("workspace-terminal.js", (path) => {
    if (path === "@xterm/xterm") return "export const Terminal = globalThis.fixtureTerminal;";
    if (path === "@xterm/addon-fit") return "export const FitAddon = globalThis.fixtureFitAddon;";
    return "";
}, "TerminalFixture");

function session(id = "term-1", options = {}) {
    return {id, name: "PowerShell 1", running: true, cols: 100, rows: 28, sequence: 0, history: "", ...options};
}

async function terminalUI(t) {
    const ui = workspace(t, {timers: true});
    const {window, find} = ui;
    const sockets = [];
    const requests = [];
    const terminals = [];
    const observers = [];
    let geometry = {cols: 100, rows: 28};
    const dialog = find("[data-terminal-rename]");
    dialog.showModal = () => dialog.setAttribute("open", "");
    dialog.close = () => dialog.removeAttribute("open");
    for (const [name, size] of [["clientWidth", 800], ["clientHeight", 250]]) {
        Object.defineProperty(window.HTMLElement.prototype, name, {configurable: true, get: () => size});
    }
    window.confirm = () => true;
    window.fetch = async (url, options) => {
        requests.push({url: new URL(url, window.location.href).href, options});
        return jsonResponse({ticket: `ticket-${requests.length}`});
    };
    window.ResizeObserver = class {
        constructor(callback) { observers.push(callback); }
        observe() {}
    };
    window.WebSocket = class extends window.EventTarget {
        static CONNECTING = 0;
        static OPEN = 1;
        static CLOSING = 2;
        static CLOSED = 3;

        constructor(url, protocols) {
            super();
            this.url = url.toString();
            this.protocols = Array.from(protocols);
            this.readyState = window.WebSocket.CONNECTING;
            this.bufferedAmount = 0;
            this.sent = [];
            sockets.push(this);
        }

        send(payload) { this.sent.push(JSON.parse(payload)); }

        deliver(payload) {
            this.readyState = window.WebSocket.OPEN;
            this.dispatchEvent(new window.MessageEvent("message", {data: JSON.stringify(payload)}));
        }

        close(code = 1000) {
            this.readyState = window.WebSocket.CLOSED;
            this.dispatchEvent(new window.CloseEvent("close", {code}));
        }
    };
    window.fixtureTerminal = class {
        constructor(options) {
            this.options = options;
            this.cols = options.cols;
            this.rows = options.rows;
            this.writes = [];
            this.clearCount = 0;
            this.disposed = false;
            this.osc = new Map();
            this.parser = {registerOscHandler: (code, handle) => this.osc.set(code, handle)};
            terminals.push(this);
        }

        loadAddon() {}
        open() {}
        focus() {}
        dispose() { this.disposed = true; }
        clear() { this.clearCount++; }
        onData(callback) { this.input = callback; }
        resize(cols, rows) { Object.assign(this, {cols, rows}); }
        write(text, callback) { this.writes.push(text); callback?.(); }
    };
    window.fixtureFitAddon = class {
        proposeDimensions() { return geometry; }
    };
    window.eval(source);
    await until(() => sockets.length === 1);
    const action = (name) => find(`[data-terminal-action="${name}"]`);
    return {
        ...ui, sockets, requests, terminals, action,
        resize(cols, rows) {
            geometry = {cols, rows};
            for (const observe of observers) observe();
        },
    };
}

test("uses a CSRF-protected ticket and enables new tabs only after the socket snapshot", async (t) => {
    const {requests, sockets, action, terminals} = await terminalUI(t);
    const socket = sockets[0];

    assert.equal(requests[0].url, "https://eqa.test/api/projects/sample/terminal-ticket/");
    assert.equal(requests[0].options.headers["X-CSRFToken"], "fixture-csrf");
    assert.equal(socket.url, "wss://eqa.test/ws/projects/sample/terminal/");
    assert.deepEqual(socket.protocols, ["eqa-terminal", "eqa-ticket.ticket-1"]);
    assert.equal(action("create").disabled, true);
    socket.deliver({type: "snapshot", sessions: []});
    action("create").click();

    assert.deepEqual(socket.sent[0], {action: "create", cols: 80, rows: 24});
    assert.equal(action("create").disabled, true);
    socket.deliver({type: "sessions", sessions: [session()]});
    assert.equal(action("create").disabled, false);
    assert.equal(terminals.length, 1);
});

test("forwards input, interrupt, and resize for the active session and renders output", async (t) => {
    const {sockets, terminals, action, resize} = await terminalUI(t);
    const socket = sockets[0];
    socket.deliver({type: "snapshot", sessions: [session("term-1", {history: "PS> ", sequence: 1})]});
    const terminal = terminals[0];

    terminal.input("Get-Location\r");
    action("interrupt").click();
    resize(120, 40);
    socket.deliver({type: "output", id: "term-1", sequence: 2, data: "workspace\r\n"});
    socket.deliver({type: "output", id: "term-1", sequence: 2, data: "duplicate"});
    action("clear").click();
    socket.deliver({type: "cleared", id: "term-1", sequence: 3});

    assert.deepEqual(socket.sent, [
        {action: "input", id: "term-1", data: "Get-Location\r"},
        {action: "interrupt", id: "term-1"},
        {action: "resize", id: "term-1", cols: 120, rows: 40},
        {action: "clear", id: "term-1"},
    ]);
    assert.deepEqual(terminal.writes, ["PS> ", "workspace\r\n"]);
    assert.equal(terminal.clearCount, 1);
    assert.equal(terminal.osc.get(52)(), true);
});

test("renames and closes the selected tab rather than its neighbor", async (t) => {
    const {window, find, sockets, action, terminals} = await terminalUI(t);
    const socket = sockets[0];
    const first = session();
    const second = session("term-2", {name: "PowerShell 2"});
    socket.deliver({type: "snapshot", sessions: [first, second]});
    find("#local-terminal-tab-term-2").click();
    action("rename").click();
    const form = find("[data-terminal-rename-form]");
    form.elements.name.value = "QA terminal";
    form.dispatchEvent(new window.Event("submit", {bubbles: true, cancelable: true}));
    socket.deliver({type: "sessions", sessions: [first, {...second, name: "QA terminal"}]});

    assert.equal(find("#local-terminal-tab-term-2").textContent, "QA terminal");
    action("close").click();
    assert.deepEqual(socket.sent, [
        {action: "rename", id: "term-2", name: "QA terminal"},
        {action: "close", id: "term-2"},
    ]);
    socket.deliver({type: "sessions", sessions: [first]});
    assert.equal(find("#local-terminal-tab-term-2"), null);
    assert.equal(find("#local-terminal-tab-term-1").getAttribute("aria-selected"), "true");
    assert.equal(terminals[1].disposed, true);
});

test("reconnects with a fresh ticket and restores the selected session and transcript", async (t) => {
    const {find, sockets, requests, terminals, flushTimers} = await terminalUI(t);
    const first = session();
    const second = session("term-2", {name: "PowerShell 2"});
    sockets[0].deliver({type: "snapshot", sessions: [first, second]});
    find("#local-terminal-tab-term-2").click();
    sockets[0].close(1006);

    assert.equal(find("[data-terminal-status]").textContent, "Reconnecting…");
    flushTimers();
    await until(() => sockets.length === 2);
    assert.equal(requests.length, 2);
    assert.equal(sockets[1].protocols[1], "eqa-ticket.ticket-2");
    sockets[1].deliver({
        type: "snapshot", sessions: [first, {...second, sequence: 2, history: "replayed output"}],
    });

    assert.equal(find("#local-terminal-tab-term-2").getAttribute("aria-selected"), "true");
    assert.deepEqual(terminals.at(-1).writes, ["replayed output"]);
    assert.equal(find("[data-terminal-status]").textContent, "Connected");
});

test("requests one snapshot for an output gap and resumes after it arrives", async (t) => {
    const {sockets, terminals} = await terminalUI(t);
    const socket = sockets[0];
    socket.deliver({type: "snapshot", sessions: [session()]});
    socket.deliver({type: "output", id: "term-1", sequence: 3, data: "gap"});
    socket.deliver({type: "output", id: "term-1", sequence: 4, data: "waiting"});

    assert.deepEqual(socket.sent, [{action: "sync"}]);
    assert.deepEqual(terminals[0].writes, []);
    socket.deliver({type: "snapshot", sessions: [session("term-1", {history: "recovered", sequence: 4})]});
    socket.deliver({type: "output", id: "term-1", sequence: 5, data: " then resumed"});

    assert.equal(terminals[0].disposed, true);
    assert.deepEqual(terminals[1].writes, ["recovered", " then resumed"]);
});

test("does not automatically reconnect once terminal access is revoked", async (t) => {
    const {find, sockets, action, flushTimers} = await terminalUI(t);
    sockets[0].deliver({type: "snapshot", sessions: [session()]});
    sockets[0].close(4403);
    flushTimers();

    assert.equal(sockets.length, 1);
    assert.equal(action("interrupt").disabled, true);
    assert.equal(find("[data-terminal-reconnect]").hidden, false);
    assert.match(find("[data-terminal-status]").textContent, /access ended/);
});
