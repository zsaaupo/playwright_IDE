import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { jsonResponse, until, workspace } from "./workspace-fixture.mjs";

const source = readFileSync(new URL("../../static/js/workspace-assistant.js", import.meta.url), "utf8");
const base = "/api/projects/sample/assistant/";
const session = {id: "session", title: "Employee QA", updated_at: "2026-12-28T10:00:00Z", turns: []};
const proposal = {id: "draft", path: "tests/employee.spec.ts", before: null, content: "test('employee')", status: "pending"};
const draft = {
    id: "turn-1", message: "Cover employees", intent: "qa_generate", proposals: [proposal],
    coverage: [{workflow: "Employee creation", status: "proposed", path: proposal.path}],
};
const saved = {...session, turns: [draft]};

function ndjson(...events) {
    return events.map((event) => JSON.stringify(event) + "\n").join("");
}

async function assistantUI(t, {existing = null, generationError = null} = {}) {
    const ui = workspace(t, {assistant: true});
    const {window, find, root} = ui;
    const button = (name) => find(`[data-agent-${name}]`);
    const requests = [];
    const decisions = [];
    const savedPaths = [];
    const encoder = new TextEncoder();
    let stream;
    let recovered = existing ?? session;
    let generation;
    window.TextDecoder = TextDecoder;
    window.AbortSignal = AbortSignal;
    const dialog = button("review");
    dialog.showModal = () => dialog.setAttribute("open", "");
    dialog.close = () => dialog.removeAttribute("open");
    root.addEventListener("workspace-agent-saved", (event) => savedPaths.push(...event.detail.paths));
    window.fetch = async (url, request) => {
        const path = url.pathname.slice(base.length);
        assert.ok(url.pathname.startsWith(base));
        requests.push({path, ...request});
        if (path === "" && request.method === "GET") {
            return jsonResponse({
                conversations: existing ? [existing] : [],
                providers: [{id: "openai", label: "OpenAI", models: ["offline"]}],
            });
        }
        if (path === "" && request.method === "POST") return jsonResponse(session);
        if (path === "session/" && request.method === "GET") return jsonResponse(recovered);
        if (path === "session/generate/") {
            generation = request;
            if (generationError) return jsonResponse({error: {message: generationError}}, 400);
            return {
                ok: true,
                body: new ReadableStream({
                    start(controller) {
                        stream = controller;
                        request.signal.addEventListener("abort", () => controller.error(request.signal.reason), {once: true});
                    },
                }),
            };
        }
        if (path === "session/proposals/draft/") {
            const {decision} = JSON.parse(request.body);
            decisions.push(decision);
            return jsonResponse({...proposal, status: decision === "apply" ? "applied" : "rejected"});
        }
        assert.fail(`Unexpected ${request.method} ${path}`);
    };
    window.eval(source);
    await until(() => !button("new").disabled);
    if (existing) find(".ide-agent-session").click();
    else button("new").click();
    await until(() => !button("send").disabled && !button("chat").hidden);
    return {
        ...ui, button, requests, savedPaths, decisions,
        async submit(action = "generate-qa") {
            find('[name="message"]').value = "Cover employees";
            button(action).click();
            await until(() => Boolean(generation));
            return generation;
        },
        packet(data) { stream.enqueue(encoder.encode(data)); },
        disconnect() { stream.close(); },
        recover(conversation) { recovered = conversation; },
    };
}

test("QA generation handles split records and reviews a pending spec before refreshing files", async (t) => {
    const ui = await assistantUI(t);
    const request = await ui.submit();
    assert.equal(JSON.parse(request.body).intent, "qa_generate");
    assert.equal(request.headers["X-CSRFToken"], "fixture-csrf");
    const activity = ndjson({type: "activity", turn_id: draft.id, message: "Starting"});
    const tool = ndjson({type: "tool", label: "Inspect employee form"});
    ui.packet(activity + tool.slice(0, 9));
    await until(() => ui.button("status").textContent === "Starting");
    assert.equal(ui.find(".ide-agent-live li"), null);
    ui.packet(tool.slice(9) + ndjson({type: "activity", message: "Reviewing evidence"}));
    await until(() => ui.find(".ide-agent-live li")?.textContent === "Inspect employee form");
    assert.equal(ui.root.querySelectorAll(".ide-agent-live li").length, 1);
    ui.packet(ndjson({type: "complete", conversation: saved}));
    await until(() => ui.button("status").textContent.includes("1 QA draft needs review"));
    assert.deepEqual(ui.savedPaths, []);
    ui.find(".ide-agent-change").click();
    assert.match(ui.find(".ide-agent-change").textContent, /Not run/);
    assert.equal(ui.button("after").textContent, proposal.content);
    ui.button("apply").click();
    await until(() => ui.find(".ide-agent-change").textContent.startsWith("Saved"));
    assert.deepEqual(ui.decisions, ["apply"]);
    assert.deepEqual(ui.savedPaths, [proposal.path]);
});

test("reconnect restores a saved draft without reissuing generation, and Reject leaves files alone", async (t) => {
    const ui = await assistantUI(t);
    await ui.submit();
    ui.packet(ndjson({type: "activity", turn_id: draft.id, message: "Starting"}));
    ui.recover(saved);
    ui.disconnect();
    await until(() => Boolean(ui.find(".ide-agent-change")));
    ui.find(".ide-agent-change").click();
    ui.button("reject").click();
    await until(() => ui.find(".ide-agent-change").textContent.startsWith("Rejected"));
    assert.deepEqual(ui.savedPaths, []);
    assert.deepEqual(ui.decisions, ["reject"]);
    assert.deepEqual(ui.requests.map(({path}) => path), ["", "", "session/generate/", "session/", "session/proposals/draft/"]);
});

test("previous sessions render and streamed errors are visible with HTTP success", async (t) => {
    const legacy = {...session, turns: [{message: "Hello", summary: "<b>Plain text</b>", proposals: []}]};
    const ui = await assistantUI(t, {existing: legacy});
    assert.equal(ui.find(".ide-agent-reply").textContent, "<b>Plain text</b>");
    assert.equal(ui.find(".ide-agent-reply b"), null);
    const request = await ui.submit("send");
    assert.equal(JSON.parse(request.body).intent, undefined);
    ui.packet(ndjson({type: "error", message: "The agent timed out."}));
    await until(() => ui.button("status").textContent === "The agent timed out.");
    assert.equal(ui.button("send").disabled, false);
});

test("Stop aborts generation and checks the saved session without replaying the prompt", async (t) => {
    const ui = await assistantUI(t);
    const request = await ui.submit();
    ui.packet(ndjson({type: "activity", turn_id: draft.id, message: "Starting"}));
    await until(() => ui.button("status").textContent === "Starting");
    ui.button("stop").click();
    await until(() => ui.button("status").textContent.startsWith("Agent stopped"));
    assert.equal(request.signal.aborted, true);
    assert.equal(ui.button("generate-qa").disabled, false);
    assert.deepEqual(ui.requests.map(({path}) => path), ["", "", "session/generate/", "session/"]);
});

test("generation validation preserves the message for a retry", async (t) => {
    const error = "Create a tests folder in Explorer, then retry QA generation.";
    const ui = await assistantUI(t, {generationError: error});
    await ui.submit();
    await until(() => ui.button("status").textContent === error);
    assert.equal(ui.find('[name="message"]').value, "Cover employees");
    assert.equal(ui.button("generate-qa").disabled, false);
});
