import { Terminal } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";
import "@xterm/xterm/css/xterm.css";

const panel = document.querySelector("[data-local-terminal]");
if (panel) bindTerminal(panel);

function bindTerminal(panel) {
    const root = panel.closest("[data-workspace]");
    const find = (selector) => panel.querySelector(selector);
    const controls = [...panel.querySelectorAll("[data-terminal-action]")];
    const status = find("[data-terminal-status]");
    const tabs = find("[data-terminal-tabs]");
    const tools = find("[data-terminal-tools]");
    const screens = find("[data-terminal-screens]");
    const empty = find("[data-terminal-empty]");
    const reconnectButton = find("[data-terminal-reconnect]");
    const renameDialog = find("[data-terminal-rename]");
    const renameForm = find("[data-terminal-rename-form]");
    const csrf = root.querySelector('input[name="csrfmiddlewaretoken"]').value;
    const storageKey = `eqa.terminal.active.${root.dataset.user}.${root.dataset.project}`;
    const records = new Map();

    let socket = null;
    let ready = false;
    let connecting = false;
    let creating = false;
    let syncing = false;
    let suspended = false;
    let retries = 0;
    let retryTimer;
    let renamed = null;
    let active = null;
    try {
        active = localStorage.getItem(storageKey);
    } catch {
        // The server still restores terminal tabs when browser storage is unavailable.
    }

    function theme() {
        const styles = getComputedStyle(root);
        const color = (name) => styles.getPropertyValue(name).trim();
        return {
            background: color("--surface"),
            foreground: color("--ink"),
            cursor: color("--accent"),
            selectionBackground: color("--ide-highlight"),
        };
    }

    function setStatus(message) {
        status.textContent = message;
    }

    function updateControls() {
        const record = records.get(active);
        tools.hidden = records.size === 0;
        empty.hidden = records.size > 0;
        for (const button of controls) {
            const action = button.dataset.terminalAction;
            button.disabled = !ready || (
                action === "create" ? creating : !record || (action === "interrupt" && !record.running)
            );
        }
    }

    function send(payload) {
        if (!ready || socket?.readyState !== WebSocket.OPEN) return false;
        if (socket.bufferedAmount > 128_000) {
            setStatus("Terminal input is busy. Try a smaller paste.");
            return false;
        }
        socket.send(JSON.stringify(payload));
        return true;
    }

    function sendInput(record, data) {
        if (record.id !== active || !record.running || record.replaying) return;
        let batch = "";
        for (const character of data) {
            batch += character;
            if (batch.length >= 2048) {
                if (!send({action: "input", id: record.id, data: batch})) return;
                batch = "";
            }
        }
        if (batch) send({action: "input", id: record.id, data: batch});
    }

    function createEmulator(record) {
        const terminal = new Terminal({
            cols: record.cols, rows: record.rows,
            scrollback: 2000,
            fontFamily: '"Cascadia Mono", Consolas, monospace',
            fontSize: 13,
            cursorBlink: true,
            theme: theme(),
            linkHandler: {activate() {}, allowNonHttpProtocols: false},
        });
        const fit = new FitAddon();
        terminal.loadAddon(fit);
        terminal.open(record.screen);
        terminal.parser.registerOscHandler(52, () => true);
        terminal.onData((data) => sendInput(record, data));
        record.terminal = terminal;
        record.fit = fit;
        if (record.history) {
            record.replaying = true;
            terminal.write(record.history, () => {
                if (record.terminal === terminal) record.replaying = false;
            });
            record.history = "";
        }
    }

    function fitActive() {
        const record = records.get(active);
        if (panel.hidden || !record || !record.screen.clientWidth || !record.screen.clientHeight) return;
        if (!record.terminal) createEmulator(record);
        const fitted = record.fit.proposeDimensions();
        if (!fitted) return;
        const cols = Math.max(8, Math.min(400, fitted.cols));
        const rows = Math.max(4, Math.min(200, fitted.rows));
        if (record.terminal.cols !== cols || record.terminal.rows !== rows) record.terminal.resize(cols, rows);
        if (record.running && (record.cols !== cols || record.rows !== rows) &&
            send({action: "resize", id: record.id, cols, rows})) {
            record.cols = cols;
            record.rows = rows;
        }
    }

    function select(id, focus = false) {
        active = records.has(id) ? id : records.keys().next().value || null;
        try {
            if (active) localStorage.setItem(storageKey, active);
            else localStorage.removeItem(storageKey);
        } catch {
            // Selection remains available in the current connection.
        }
        for (const record of records.values()) {
            const selected = record.id === active;
            record.screen.hidden = !selected;
            record.button.tabIndex = selected ? 0 : -1;
            record.button.setAttribute("aria-selected", selected);
        }
        updateControls();
        fitActive();
        if (focus) records.get(active)?.terminal?.focus();
    }

    function disposeEmulator(record) {
        record.terminal?.dispose();
        record.terminal = null;
        record.fit = null;
        record.replaying = false;
        record.queued = 0;
    }

    function createRecord(info) {
        const button = document.createElement("button");
        const screen = document.createElement("div");
        button.id = `local-terminal-tab-${info.id}`;
        button.type = "button";
        button.className = "ide-file-row";
        button.setAttribute("role", "tab");
        button.setAttribute("aria-controls", `local-terminal-${info.id}`);
        button.addEventListener("click", () => select(info.id, true));
        screen.id = `local-terminal-${info.id}`;
        screen.className = "ide-terminal-screen";
        screen.setAttribute("role", "tabpanel");
        screen.setAttribute("aria-labelledby", button.id);
        screen.hidden = true;
        tabs.append(button);
        screens.append(screen);
        return {id: info.id, button, screen, sequence: 0, history: "", queued: 0};
    }

    function reconcile(sessions, snapshot = false) {
        const seen = new Set(sessions.map((item) => item.id));
        const firstNew = sessions.find((item) => !records.has(item.id))?.id;
        for (const [id, record] of records) {
            if (seen.has(id)) continue;
            disposeEmulator(record);
            record.button.remove();
            record.screen.remove();
            records.delete(id);
        }
        for (const info of sessions) {
            const record = records.get(info.id) || createRecord(info);
            records.set(info.id, record);
            const {name, running, cols, rows} = info;
            Object.assign(record, {name, running, cols, rows});
            record.button.textContent = running ? name : `${name} · Exited`;
            if (snapshot) {
                disposeEmulator(record);
                record.history = info.history;
                record.sequence = info.sequence;
            }
        }
        const newlyCreated = creating && firstNew;
        if (newlyCreated) {
            creating = false;
            setStatus("Connected");
        }
        select(newlyCreated || active, Boolean(newlyCreated));
    }

    function resync() {
        if (!syncing && send({action: "sync"})) syncing = true;
    }

    function terminalStream(event) {
        const record = records.get(event.id);
        if (!record || syncing || event.sequence <= record.sequence) return;
        if (event.sequence !== record.sequence + 1) {
            resync();
            return;
        }
        record.sequence = event.sequence;
        if (event.type === "cleared") {
            record.history = "";
            record.terminal?.clear();
        } else if (!record.terminal) {
            record.history = (record.history + event.data).slice(-48_000);
        } else if (record.queued + event.data.length > 128_000) {
            resync();
        } else {
            const terminal = record.terminal;
            record.queued += event.data.length;
            terminal.write(event.data, () => {
                if (record.terminal === terminal) record.queued -= event.data.length;
            });
        }
    }

    function receive(event) {
        const payload = JSON.parse(event.data);
        if (payload.type === "snapshot") {
            ready = true;
            syncing = false;
            retries = 0;
            setStatus("Connected");
            reconcile(payload.sessions, true);
        } else if (payload.type === "sessions") {
            reconcile(payload.sessions);
        } else if (payload.type === "output" || payload.type === "cleared") {
            terminalStream(payload);
        } else if (payload.type === "error") {
            creating = false;
            setStatus(payload.message);
            updateControls();
        }
    }

    function retry() {
        if (suspended) return;
        if (++retries <= 5) {
            setStatus("Reconnecting…");
            retryTimer = window.setTimeout(connect, Math.min(500 * (2 ** retries), 8000));
        } else {
            setStatus("Disconnected");
            reconnectButton.hidden = false;
        }
    }

    async function connect() {
        if (suspended || connecting || (socket && socket.readyState < WebSocket.CLOSING)) return;
        connecting = true;
        reconnectButton.hidden = true;
        setStatus("Connecting…");
        try {
            const response = await fetch(panel.dataset.ticketUrl, {
                method: "POST",
                credentials: "same-origin",
                headers: {"Accept": "application/json", "X-CSRFToken": csrf},
            });
            if (response.status === 403) {
                setStatus("Local terminal access is unavailable.");
                reconnectButton.hidden = false;
                return;
            }
            if (!response.ok) throw new Error("Terminal connection unavailable");
            const {ticket} = await response.json();
            if (suspended) return;
            const url = new URL(panel.dataset.socketPath, location.href);
            url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
            const connection = new WebSocket(url, ["eqa-terminal", `eqa-ticket.${ticket}`]);
            socket = connection;
            connection.addEventListener("message", receive);
            connection.addEventListener("close", (event) => {
                if (socket !== connection) return;
                socket = null;
                ready = false;
                creating = false;
                syncing = false;
                updateControls();
                if (event.code === 4403) {
                    setStatus("Terminal access ended. Reconnect after signing in.");
                    reconnectButton.hidden = false;
                } else {
                    retry();
                }
            });
        } catch {
            retry();
        } finally {
            connecting = false;
        }
    }

    for (const button of controls) {
        button.addEventListener("click", () => {
            const action = button.dataset.terminalAction;
            const record = records.get(active);
            if (action === "create") {
                creating = send({action, cols: record?.cols || 80, rows: record?.rows || 24});
                if (creating && panel.dataset.terminalBackend === "podman") setStatus("Starting isolated terminal…");
                updateControls();
            } else if (!record) {
                return;
            } else if (action === "rename") {
                renamed = record.id;
                renameForm.elements.name.value = record.name;
                renameDialog.showModal();
                renameForm.elements.name.select();
            } else if (action !== "close" || !record.running || window.confirm("Close this running terminal?")) {
                send({action, id: record.id});
            }
        });
    }

    find("[data-terminal-rename-cancel]").addEventListener("click", () => renameDialog.close());
    renameForm.addEventListener("submit", (event) => {
        event.preventDefault();
        if (renamed && send({action: "rename", id: renamed, name: renameForm.elements.name.value})) {
            renameDialog.close();
        }
    });
    tabs.addEventListener("keydown", (event) => {
        const order = [...records.keys()];
        const index = order.indexOf(active);
        if (index === -1 || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        event.preventDefault();
        const next = event.key === "Home" ? 0 : event.key === "End" ? order.length - 1 :
            (index + (event.key === "ArrowLeft" ? -1 : 1) + order.length) % order.length;
        select(order[next]);
        records.get(active).button.focus();
    });
    reconnectButton.addEventListener("click", () => {
        retries = 0;
        window.clearTimeout(retryTimer);
        connect();
    });

    const applyTheme = () => {
        const colors = theme();
        for (const record of records.values()) {
            if (record.terminal) record.terminal.options.theme = colors;
        }
    };
    new ResizeObserver(fitActive).observe(screens);
    new MutationObserver(applyTheme).observe(document.documentElement, {attributeFilter: ["data-theme"]});
    window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", applyTheme);
    window.addEventListener("pagehide", () => {
        suspended = true;
        window.clearTimeout(retryTimer);
        socket?.close(1000);
    });
    window.addEventListener("pageshow", (event) => {
        if (event.persisted) {
            suspended = false;
            retries = 0;
            connect();
        }
    });
    updateControls();
    connect();
}
