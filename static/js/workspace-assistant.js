(() => {
    "use strict";

    const pane = document.querySelector("[data-assistant-url]");
    if (!pane) return;

    const find = (selector) => pane.querySelector(selector);
    const workspace = pane.closest("[data-workspace]");
    const form = find("[data-agent-form]");
    const model = form.elements.model;
    const message = form.elements.message;
    const history = find("[data-agent-history]");
    const sessions = find("[data-agent-sessions]");
    const chat = find("[data-agent-chat]");
    const messages = find("[data-agent-messages]");
    const status = find("[data-agent-status]");
    const dialog = find("[data-agent-review]");
    const stop = find("[data-agent-stop]");
    const send = find("[data-agent-send]");
    const generateQA = find("[data-agent-generate-qa]");
    const token = form.elements.csrfmiddlewaretoken.value;
    const base = new URL(pane.dataset.assistantUrl, window.location.href);
    const preference = "eqa.model." + workspace.dataset.user + "." + workspace.dataset.project;
    const noModel = "Enable a model in AI setup, then refresh the session list.";
    const index = new Map();
    let conversation = null;
    let selectedProposal = null;
    let controller = null;
    let busy = false;
    let saving = false;
    let initialized = false;

    async function request(path = "", {method = "GET", data, signal} = {}) {
        const headers = {"Accept": "application/json"};
        if (method !== "GET") headers["X-CSRFToken"] = token;
        if (data !== undefined) headers["Content-Type"] = "application/json";
        const response = await fetch(new URL(path, base), {
            method, headers, credentials: "same-origin", signal,
            body: data === undefined ? undefined : JSON.stringify(data),
        }).catch((error) => {
            if (signal?.aborted) throw error;
            throw new Error("Could not reach the workspace server.");
        });
        if (!response.ok) {
            const body = await response.json().catch(() => null);
            const field = Object.values(body?.error?.fields || {}).flat().find((item) => typeof item === "string");
            throw new Error(field || body?.error?.message || "The agent request failed.");
        }
        return response;
    }

    function updateControls() {
        model.disabled = busy || model.options.length === 0;
        message.readOnly = busy;
        find("[data-agent-new]").disabled = !initialized || busy;
        find("[data-agent-back]").disabled = busy;
        find("[data-agent-refresh]").disabled = busy;
        find("[data-agent-delete]").disabled = busy || !conversation;
        send.disabled = model.disabled;
        send.hidden = Boolean(controller);
        generateQA.disabled = model.disabled;
        generateQA.hidden = Boolean(controller);
        stop.hidden = !controller;
        stop.disabled = !controller || saving;
        for (const button of history.querySelectorAll("button")) button.disabled = busy;
    }

    function element(parent, tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        parent.append(node);
        return node;
    }

    function preview(proposal) {
        selectedProposal = proposal;
        find("[data-agent-review-title]").textContent = proposal.path;
        find("[data-agent-before]").textContent = proposal.before ?? "New file";
        find("[data-agent-after]").textContent = proposal.content;
        find("[data-agent-review-error]").textContent = proposal.error || "";
        for (const selector of ["[data-agent-apply]", "[data-agent-reject]"]) {
            find(selector).hidden = proposal.status !== "pending";
            find(selector).disabled = false;
        }
        dialog.showModal();
    }

    function renderHistory() {
        history.replaceChildren();
        const ordered = Array.from(index.values()).sort((a, b) => b.updated_at.localeCompare(a.updated_at));
        for (const item of ordered) {
            const row = element(history, "li");
            const button = element(row, "button", "ide-agent-session", item.title);
            button.type = "button";
            button.title = item.title;
            button.addEventListener("click", () => openConversation(item.id));
        }
        find("[data-agent-empty]").hidden = !initialized || index.size > 0;
        updateControls();
    }

    function addStep(list, step) {
        const item = element(list, "li", "", step.label);
        if (step.error) element(item, "span", "ide-hint", step.error);
        return item;
    }

    function renderCoverage(article, turn) {
        if (turn.intent !== "qa_generate") return;
        if (turn.coverage?.length) {
            const details = element(article, "details", "ide-agent-activity");
            element(details, "summary", "", "QA coverage");
            details.open = true;
            const list = element(details, "ul", "");
            for (const row of turn.coverage) {
                const item = element(list, "li", "", row.workflow);
                if (row.status === "existing") {
                    element(item, "p", "ide-hint", "Existing spec cited · " + row.path);
                    element(item, "code", "", row.excerpt);
                } else if (row.status === "proposed") {
                    element(item, "p", "ide-hint", row.path + " · Not run");
                } else {
                    element(item, "p", "ide-hint", "Coverage gap · " + row.detail);
                }
            }
        }
        if (turn.qa_script === "missing") {
            element(article, "p", "ide-hint", "This workspace has no qa script. Check its Playwright command before running tests.");
        } else if (turn.qa_script === "unverified") {
            element(article, "p", "ide-hint", "The qa script could not be verified. Check package.json before running tests.");
        }
    }

    function render() {
        find("[data-agent-title]").textContent = conversation?.title || "New session";
        messages.replaceChildren();
        for (const turn of conversation?.turns || []) {
            const article = element(messages, "article", "ide-agent-turn");
            element(article, "p", "ide-agent-user", turn.message);
            if (turn.steps?.length) {
                const details = element(article, "details", "ide-agent-activity");
                const count = turn.steps.length;
                element(details, "summary", "", count === 1 ? "1 workspace action" : count + " workspace actions");
                const list = element(details, "ul", "");
                for (const step of turn.steps) addStep(list, step);
            }
            if (turn.summary) element(article, "p", "ide-agent-reply", turn.summary);
            renderCoverage(article, turn);
            for (const proposal of turn.proposals) {
                const label = proposal.status === "applied" ? "Saved" :
                    proposal.status === "rejected" ? "Rejected" : "Review";
                const execution = turn.intent === "qa_generate" ? " · Not run" : "";
                const button = element(article, "button", "ide-agent-change", label + " · " + proposal.path + execution);
                button.type = "button";
                button.addEventListener("click", () => preview(proposal));
            }
        }
        messages.scrollTop = messages.scrollHeight;
        updateControls();
    }

    async function refreshIndex() {
        if (busy) return;
        busy = true;
        updateControls();
        try {
            const data = await (await request()).json();
            index.clear();
            for (const item of data.conversations) index.set(item.id, item);
            let previous = model.value;
            try { previous ||= localStorage.getItem(preference); } catch { /* Optional preference. */ }
            model.replaceChildren();
            for (const provider of data.providers) {
                for (const id of provider.models) {
                    model.append(new Option(provider.label + " · " + id, JSON.stringify([provider.id, id])));
                }
            }
            if (Array.from(model.options).some((item) => item.value === previous)) model.value = previous;
            initialized = true;
            status.textContent = model.options.length ? "" : noModel;
        } catch (error) {
            status.textContent = error.message;
        } finally {
            busy = false;
            renderHistory();
        }
    }

    async function openConversation(id = "", draft = "") {
        if (busy) return;
        busy = true;
        updateControls();
        try {
            conversation = id ? await (await request(id + "/")).json() : null;
            sessions.hidden = true;
            chat.hidden = false;
            message.value = draft;
            status.textContent = model.options.length ? "" : noModel;
        } catch (error) {
            status.textContent = error.message;
        } finally {
            busy = false;
            render();
            if (!chat.hidden) message.focus();
        }
    }

    async function readStream(response, activity, signal) {
        const decoder = new TextDecoder();
        const reader = response.body.getReader();
        const started = performance.now();
        let buffer = "";
        let turnId;
        try {
            while (true) {
                const chunk = await reader.read().catch(() => null);
                if (signal.aborted || !chunk || chunk.done) {
                    if (turnId) {
                        status.textContent = signal.aborted ? "Checking the saved session…" : "Connection lost. Checking the saved session…";
                        const saved = await request(conversation.id + "/", {
                            signal: AbortSignal.timeout(8000),
                        }).then((result) => result.json()).catch(() => null);
                        if (saved?.turns?.some((turn) => turn.id === turnId)) return {saved, turnId};
                    }
                    signal.throwIfAborted();
                    throw new Error("Connection lost. Reopen the session to check for saved changes.");
                }
                buffer += decoder.decode(chunk.value, {stream: true});
                const lines = buffer.split("\n");
                buffer = lines.pop();
                for (const line of lines) {
                    if (!line) continue;
                    const event = JSON.parse(line);
                    if (event.type === "tool") {
                        activity.hidden = false;
                        addStep(activity, event);
                        messages.scrollTop = messages.scrollHeight;
                        status.textContent = "Agent is working…";
                    }
                    if (event.type === "activity") {
                        if (event.turn_id) turnId = event.turn_id;
                        if (event.saving) {
                            saving = true;
                            updateControls();
                        }
                        const elapsed = Math.round((performance.now() - started) / 1000);
                        status.textContent = elapsed >= 10 ? event.message + " · " + elapsed + "s" : event.message;
                    }
                    if (event.type === "complete") return {saved: event.conversation, turnId};
                    if (event.type === "error") throw new Error(event.message);
                }
            }
        } finally {
            void reader.cancel().catch(() => {});
        }
    }

    function showSavedChanges(proposals) {
        const paths = proposals.filter((proposal) => proposal.status === "applied").map((proposal) => proposal.path);
        if (paths.length) workspace.dispatchEvent(new CustomEvent("workspace-agent-saved", {detail: {paths}}));
    }

    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const prompt = message.value.trim();
        if (busy || !model.value || !prompt) return;
        const [provider, modelId] = JSON.parse(model.value);
        const qa = event.submitter === generateQA;
        const data = {provider, model: modelId, message: prompt};
        if (qa) data.intent = "qa_generate";
        busy = true;
        controller = new AbortController();
        updateControls();
        status.textContent = "Sending message…";
        const live = element(messages, "article", "ide-agent-turn");
        element(live, "p", "ide-agent-user", prompt);
        const activity = element(live, "ul", "ide-agent-live");
        activity.hidden = true;
        messages.scrollTop = messages.scrollHeight;
        try {
            if (!conversation) {
                conversation = await (await request("", {method: "POST", signal: controller.signal})).json();
                index.set(conversation.id, conversation);
            }
            const response = await request(conversation.id + "/generate/", {
                method: "POST", data, signal: controller.signal,
            });
            const {saved, turnId} = await readStream(response, activity, controller.signal);
            conversation = saved;
            index.set(saved.id, saved);
            message.value = "";
            const proposals = saved.turns.find((turn) => turn.id === turnId)?.proposals || [];
            showSavedChanges(proposals);
            const pending = proposals.filter((proposal) => proposal.status === "pending").length;
            status.textContent = pending ? (qa ? `${pending} QA ${pending === 1 ? "draft needs" : "drafts need"} review.` :
                "Some changes need review.") : "";
        } catch (error) {
            status.textContent = error.name === "AbortError" ? "Agent stopped. Reopen the session to check its latest state." : error.message;
        } finally {
            controller = null;
            saving = false;
            busy = false;
            renderHistory();
            render();
            message.focus();
        }
    });

    async function decide(decision) {
        if (busy || !selectedProposal || selectedProposal.status !== "pending") return;
        busy = true;
        updateControls();
        const apply = find("[data-agent-apply]");
        const reject = find("[data-agent-reject]");
        apply.disabled = reject.disabled = true;
        try {
            const response = await request(conversation.id + "/proposals/" + selectedProposal.id + "/", {
                method: "POST", data: {decision},
            });
            Object.assign(selectedProposal, await response.json());
            showSavedChanges([selectedProposal]);
            dialog.close();
        } catch (error) {
            find("[data-agent-review-error]").textContent = error.message;
        } finally {
            apply.disabled = reject.disabled = false;
            busy = false;
            render();
        }
    }

    function showSessions() {
        if (busy) return;
        chat.hidden = true;
        sessions.hidden = false;
        status.textContent = model.options.length ? "" : noModel;
        find("[data-agent-new]").focus();
    }

    find("[data-agent-apply]").addEventListener("click", () => decide("apply"));
    find("[data-agent-reject]").addEventListener("click", () => decide("reject"));
    find("[data-agent-dismiss]").addEventListener("click", () => dialog.close());
    stop.addEventListener("click", () => controller?.abort());
    find("[data-agent-new]").addEventListener("click", () => openConversation());
    find("[data-agent-back]").addEventListener("click", showSessions);
    find("[data-agent-refresh]").addEventListener("click", refreshIndex);
    find("[data-agent-delete]").addEventListener("click", async () => {
        if (!conversation || busy || !window.confirm("Delete this session and its change history?")) return;
        busy = true;
        updateControls();
        try {
            await request(conversation.id + "/", {method: "DELETE"});
            index.delete(conversation.id);
            conversation = null;
        } catch (error) {
            status.textContent = error.message;
        } finally {
            busy = false;
            renderHistory();
            render();
            if (!conversation) showSessions();
        }
    });
    message.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
            event.preventDefault();
            if (!busy && !model.disabled) form.requestSubmit(send);
        }
    });
    workspace.addEventListener("workspace-ask", ({detail}) => {
        workspace.dispatchEvent(new CustomEvent("workspace-show-assistant"));
        if (busy || !initialized) return;
        const context = detail.label || detail.path;
        const reference = "In " + context + ", ";
        if (chat.hidden) {
            void openConversation(conversation?.id, reference);
        } else {
            message.setRangeText(reference, message.selectionStart, message.selectionEnd, "end");
            message.focus();
        }
    });
    model.addEventListener("change", () => {
        try { localStorage.setItem(preference, model.value); } catch { /* Optional preference. */ }
    });

    refreshIndex();
})();
