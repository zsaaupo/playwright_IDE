(() => {
    "use strict";

    const pane = document.querySelector("[data-assistant-url]");
    if (!pane) return;

    const find = (selector) => pane.querySelector(selector);
    const workspace = pane.closest("[data-workspace]");
    const form = find("[data-agent-form]");
    const history = find("[data-agent-history]");
    const messages = find("[data-agent-messages]");
    const status = find("[data-agent-status]");
    const dialog = find("[data-agent-review]");
    const model = form.elements.model;
    const token = form.elements.csrfmiddlewaretoken.value;
    const base = new URL(pane.dataset.assistantUrl, window.location.href);
    let conversation = null;
    let selectedProposal = null;
    let controller = null;
    let busy = false;
    let initialized = false;

    async function request(path = "", {method = "GET", data, signal} = {}) {
        const headers = {"Accept": "application/json"};
        if (method !== "GET") headers["X-CSRFToken"] = token;
        if (data !== undefined) headers["Content-Type"] = "application/json";
        const response = await fetch(new URL(path, base), {
            method, headers, credentials: "same-origin", signal,
            body: data === undefined ? undefined : JSON.stringify(data),
        });
        if (!response.ok) {
            const body = await response.json().catch(() => null);
            const field = Object.values(body?.error?.fields || {}).flat().find((item) => typeof item === "string");
            throw new Error(field || body?.error?.message || "The assistant request failed.");
        }
        return response;
    }

    function updateControls() {
        model.disabled = busy || model.options.length === 0;
        history.disabled = !initialized || busy;
        find("[data-agent-new]").disabled = !initialized || busy;
        find("[data-agent-send]").disabled = !initialized || model.disabled;
        find("[data-agent-stop]").disabled = !controller;
        find("[data-agent-delete]").disabled = busy || !conversation;
    }

    function paragraph(parent, text, className = "") {
        const line = document.createElement("p");
        line.textContent = text;
        if (className) line.className = className;
        parent.append(line);
        return line;
    }

    function preview(proposal) {
        selectedProposal = proposal;
        find("[data-agent-review-title]").textContent = proposal.path;
        find("[data-agent-before]").textContent = proposal.before ?? "New file";
        find("[data-agent-after]").textContent = proposal.content;
        find("[data-agent-review-error]").textContent = "";
        for (const selector of ["[data-agent-apply]", "[data-agent-reject]"]) {
            find(selector).disabled = proposal.status !== "pending";
        }
        dialog.showModal();
    }

    function render() {
        messages.replaceChildren();
        for (const turn of conversation?.turns || []) {
            const article = document.createElement("article");
            article.className = "ide-agent-turn";
            paragraph(article, turn.message);
            if (turn.attachments?.length) paragraph(article, turn.attachments.join(", "), "ide-hint");
            paragraph(article, turn.summary);
            const usage = turn.usage;
            if (usage.input_tokens !== undefined || usage.output_tokens !== undefined) {
                paragraph(article, `${usage.input_tokens ?? "—"} input / ${usage.output_tokens ?? "—"} output tokens`, "ide-hint");
            }
            for (const proposal of turn.proposals) {
                const button = document.createElement("button");
                button.type = "button";
                const label = proposal.status === "pending" ? "Review" : proposal.status === "applied" ? "Applied" : "Rejected";
                button.textContent = `${label} ${proposal.path}`;
                button.addEventListener("click", () => preview(proposal));
                article.append(button);
            }
            messages.append(article);
        }
        messages.scrollTop = messages.scrollHeight;
        history.value = conversation?.id || "";
        updateControls();
    }

    function addHistory(item) {
        const existing = Array.from(history.options).find((option) => option.value === item.id);
        if (existing) existing.textContent = item.title;
        else history.append(new Option(item.title, item.id));
    }

    async function openConversation(id) {
        busy = true;
        updateControls();
        try {
            conversation = id ? await (await request(`${id}/`)).json() : null;
            status.textContent = model.options.length ? "" : "Configure a provider and Playwright skill to send messages.";
        } catch (error) {
            status.textContent = error.message;
        } finally {
            busy = false;
            render();
        }
    }

    async function readStream(response, pending) {
        const decoder = new TextDecoder();
        const reader = response.body.getReader();
        let buffer = "";
        while (true) {
            const {done, value} = await reader.read();
            buffer += decoder.decode(value, {stream: !done});
            const lines = buffer.split("\n");
            buffer = lines.pop();
            for (const line of lines) {
                if (!line) continue;
                const event = JSON.parse(line);
                if (event.type === "delta") {
                    pending.append(document.createTextNode(event.text));
                    messages.scrollTop = messages.scrollHeight;
                }
                if (event.type === "activity") status.textContent = event.message;
                if (event.type === "complete") return event.conversation;
                if (event.type === "error") throw new Error(event.message);
            }
            if (done) throw new Error("The response ended before it was saved.");
        }
    }

    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (busy || model.selectedIndex < 0) return;
        const message = form.elements.message.value.trim();
        if (!message) return;
        const files = [...new Set(form.elements.files.value.split(/\r?\n/).map((line) => line.trim()).filter(Boolean))];
        const attachments = Array.from(form.elements.attachments.files);
        if (attachments.length > 3 || attachments.some((file) => file.size > 12 * 1024)) {
            status.textContent = "Attach up to three text files of at most 12 KiB each.";
            return;
        }
        const [provider, modelId] = JSON.parse(model.value);
        busy = true;
        controller = new AbortController();
        updateControls();
        status.textContent = "Sending request…";
        const live = document.createElement("article");
        live.className = "ide-agent-turn";
        paragraph(live, message);
        const pending = paragraph(live, "");
        messages.append(live);
        try {
            const context = await Promise.all(attachments.map(async (file) => ({
                name: file.name,
                content: new TextDecoder("utf-8", {fatal: true}).decode(await file.arrayBuffer()),
            })));
            controller.signal.throwIfAborted();
            if (!conversation) {
                conversation = await (await request("", {method: "POST"})).json();
                addHistory(conversation);
            }
            const response = await request(`${conversation.id}/generate/`, {
                method: "POST", data: {provider, model: modelId, message, files, attachments: context},
                signal: controller.signal,
            });
            conversation = await readStream(response, pending);
            addHistory(conversation);
            form.elements.message.value = "";
            form.elements.attachments.value = "";
            status.textContent = "";
        } catch (error) {
            status.textContent = error.name === "AbortError" ? "Generation stopped." : error.message;
        } finally {
            controller = null;
            busy = false;
            render();
        }
    });

    async function decide(decision) {
        if (busy || !selectedProposal || selectedProposal.status !== "pending") return;
        busy = true;
        updateControls();
        try {
            const response = await request(`${conversation.id}/proposals/${selectedProposal.id}/`, {
                method: "POST", data: {decision},
            });
            Object.assign(selectedProposal, await response.json());
            if (selectedProposal.status === "applied") {
                workspace.dispatchEvent(new CustomEvent("workspace-proposal-applied", {
                    detail: {path: selectedProposal.path},
                }));
            }
            dialog.close();
        } catch (error) {
            find("[data-agent-review-error]").textContent = error.message;
        } finally {
            busy = false;
            render();
        }
    }

    find("[data-agent-apply]").addEventListener("click", () => decide("apply"));
    find("[data-agent-reject]").addEventListener("click", () => decide("reject"));
    find("[data-agent-dismiss]").addEventListener("click", () => dialog.close());
    find("[data-agent-stop]").addEventListener("click", () => controller?.abort());
    find("[data-agent-new]").addEventListener("click", () => openConversation(""));
    history.addEventListener("change", () => openConversation(history.value));
    find("[data-agent-delete]").addEventListener("click", async () => {
        if (!conversation || busy || !window.confirm("Delete this conversation and its stored proposals?")) return;
        busy = true;
        updateControls();
        try {
            await request(`${conversation.id}/`, {method: "DELETE"});
            history.selectedOptions[0]?.remove();
            conversation = null;
            status.textContent = "Conversation deleted.";
        } catch (error) {
            status.textContent = error.message;
        } finally {
            busy = false;
            render();
        }
    });
    find("[data-agent-reference]").addEventListener("click", () => {
        const selected = workspace.querySelector("[data-file-selection]:not([hidden]) [data-file-selected-label]");
        const path = selected?.textContent.trim();
        if (!path) {
            status.textContent = "Select a Playwright file in Explorer first.";
            return;
        }
        const field = form.elements.files;
        field.value = [...new Set([...field.value.split(/\r?\n/).filter(Boolean), path])].join("\n");
        status.textContent = "File added to the request.";
    });

    (async () => {
        updateControls();
        try {
            const index = await (await request()).json();
            for (const item of index.conversations) addHistory(item);
            for (const provider of index.providers) {
                for (const id of provider.models) {
                    model.append(new Option(`${provider.label} · ${id}`, JSON.stringify([provider.id, id])));
                }
            }
            initialized = true;
            await openConversation(index.conversations[0]?.id);
        } catch (error) {
            status.textContent = error.message;
        }
    })();
})();
