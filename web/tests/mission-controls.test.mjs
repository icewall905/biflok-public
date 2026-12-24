import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { after, before, describe, it } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));

let server;
let api;
let controls;

before(async () => {
  server = await createServer({
    root,
    configFile: false,
    logLevel: "error",
    appType: "custom",
    server: { middlewareMode: true, ws: false },
    optimizeDeps: { noDiscovery: true, include: [] },
  });
  api = await server.ssrLoadModule("/src/lib/api.ts");
  controls = await server.ssrLoadModule("/src/pages/missions/controls.tsx");
});

after(async () => {
  await server.close();
});

const MISSION_ID = "8a1d0f4e-6a4b-4c3d-9e2f-0b7c6d5a4e31";

const mission = (overrides = {}) => ({
  id: MISSION_ID,
  mode: "read_only",
  status: "running",
  goal: "Summarise the synthetic release notes",
  persona_id: "3f2b1c0d-5e6f-4a7b-8c9d-1e2f3a4b5c6d",
  origin_channel: "web",
  created_at: "2026-01-02T03:00:00Z",
  updated_at: "2026-01-02T03:01:00Z",
  deadline_at: "2026-01-02T04:00:00Z",
  finished_at: null,
  ...overrides,
});

const budget = {
  max_model_calls: 8,
  max_tool_calls: 8,
  max_output_tokens: 2000,
  spent_model_calls: 1,
  spent_tool_calls: 0,
  spent_output_tokens: 120,
  reserved_model_calls: 0,
  reserved_tool_calls: 0,
  reserved_output_tokens: 0,
};

const detail = (overrides = {}) => ({
  collected_at: "2026-01-02T03:02:00Z",
  mission: mission(),
  result_summary: null,
  budget,
  assignments: [],
  dependencies: [],
  findings: [],
  proposals: [],
  can_cancel: true,
  can_retry: false,
  trace_id: null,
  ...overrides,
});

function recorder(result = {}) {
  const calls = [];
  const request = (path, body, method, options) => {
    calls.push({ path, body, method, options });
    return Promise.resolve(result);
  };
  return { calls, request };
}

function rejecting(error) {
  const calls = [];
  const request = (path, body, method, options) => {
    calls.push({ path, body, method, options });
    return Promise.reject(error);
  };
  return { calls, request };
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const renderControls = (overrides = {}, props = {}) => renderToStaticMarkup(createElement(controls.MissionControls, {
  request: () => Promise.resolve({}),
  errors: () => {},
  detail: detail(overrides),
  onRefresh: () => {},
  ...props,
}));

const renderDialog = (props = {}) => renderToStaticMarkup(createElement(controls.CancelDialog, {
  onConfirm: () => {},
  onBack: () => {},
  ...props,
}));

const buttonTags = markup => [...markup.matchAll(/<button\b[^>]*>[\s\S]*?<\/button>/g)].map(([tag]) => tag);

describe("server-owned capabilities", () => {
  it("renders Cancel only when can_cancel is true and never renders Retry", () => {
    for (const canCancel of [false, true]) {
      for (const canRetry of [false, true]) {
        const markup = renderControls({ can_cancel: canCancel, can_retry: canRetry });
        if (canCancel) {
          assert.match(markup, /class="[^"]*mission-controls-cancel[^"]*"[^>]*>Cancel mission</);
          assert.doesNotMatch(markup, /<button[^>]*disabled/);
        } else {
          assert.doesNotMatch(markup, /mission-controls-cancel/);
          assert.doesNotMatch(markup, /<button\b/);
          assert.doesNotMatch(markup, />Cancel mission</);
        }
        assert.doesNotMatch(markup, /Retry mission|>Retry<|retry the mission/i);
        for (const tag of buttonTags(markup)) {
          assert.doesNotMatch(tag, /retry/i);
        }
      }
    }
  });

  it("only accepts the server's boolean true and always refuses retry", () => {
    for (const value of [undefined, null, "true", 1, {}, []]) {
      assert.deepEqual(
        controls.missionControlCapabilities({ can_cancel: value, can_retry: true }),
        { cancel: false, retry: false },
        `${String(value)} is not a server capability grant`,
      );
    }
    assert.deepEqual(
      controls.missionControlCapabilities({ can_cancel: true, can_retry: true }),
      { cancel: true, retry: false },
    );
  });

  it("starts quiet: trigger only, no dialog, no optimistic status and no request", () => {
    const { calls, request } = recorder();
    const markup = renderControls({}, { request });
    assert.match(markup, /Cancel mission/);
    assert.doesNotMatch(markup, /role="dialog"|aria-modal|Confirm cancellation|Cancel this mission\?/);
    assert.doesNotMatch(markup, /Cancellation requested|The mission changed before|Cancellation could not/);
    assert.match(markup, /role="status"/);
    assert.deepEqual(calls, []);
  });
});

describe("confirmation before cancellation", () => {
  it("needs a second explicit step: opening only enters confirmation, never submits", () => {
    const { calls, request } = recorder();
    renderControls({}, { request });
    assert.deepEqual(calls, []);

    const source = readFileSync(new URL("../src/pages/missions/controls.tsx", import.meta.url), "utf8");
    assert.match(source, /onClick=\{openConfirmation\}/);
    assert.match(source, /function openConfirmation\(\) \{\s*setStatus\(null\);\s*setConfirming\(true\);/);
    const componentSource = source.slice(source.indexOf("export function MissionControls"));
    assert.doesNotMatch(componentSource, /cancelMission\(/);
    assert.equal((source.match(/cancelMission\(/g) ?? []).length, 1, "only the submit helper sends it");
    assert.equal((source.match(/await submitCancel\(/g) ?? []).length, 1, "only the confirm handler submits");
    assert.match(source, /onConfirm=\{\(\) => void confirmCancel\(\)\}/);
  });

  it("renders an accessible modal with clear labels and controls", () => {
    const markup = renderDialog({ titleId: "cancel-title", bodyId: "cancel-body" });
    assert.match(markup, /role="dialog"/);
    assert.match(markup, /aria-modal="true"/);
    assert.match(markup, /aria-labelledby="cancel-title"/);
    assert.match(markup, /aria-describedby="cancel-body"/);
    assert.match(markup, /<h2 id="cancel-title"[^>]*>Cancel this mission\?<\/h2>/);
    assert.match(markup, /<p id="cancel-body"[^>]*>[\s\S]*stops new work and fences attempts[\s\S]*<\/p>/);
    assert.match(markup, /tabindex="-1"/);
    const tags = buttonTags(markup);
    assert.equal(tags.length, 2);
    assert.match(tags[0], /type="button"/);
    assert.match(tags[0], />Confirm cancellation<\/button>/);
    assert.match(tags[1], /type="button"/);
    assert.match(tags[1], />Back<\/button>/);
    for (const tag of tags) assert.doesNotMatch(tag, /retry/i);
  });

  it("disables confirmation and dismissal while the request is busy", () => {
    const markup = renderDialog({ busy: true });
    assert.match(markup, /aria-busy="true"/);
    assert.doesNotMatch(markup, /Confirm cancellation/);
    const tags = buttonTags(markup);
    assert.equal(tags.length, 2);
    assert.match(tags[0], /disabled=""/);
    assert.match(tags[0], /aria-busy="true"/);
    assert.match(tags[0], />Requesting cancellation…<\/button>/);
    assert.match(tags[1], /disabled=""/);
    assert.match(tags[1], />Back<\/button>/);
  });

  it("says cancellation stops new work and fences attempts and promises no undo, retry or rollback", () => {
    const copy = controls.cancelConfirmationCopy();
    assert.equal(copy.title, controls.CANCEL_DIALOG_TITLE);
    assert.equal(copy.body, controls.CANCEL_DIALOG_BODY);
    assert.equal(copy.confirmLabel, controls.CANCEL_CONFIRM_LABEL);
    assert.equal(copy.busyLabel, controls.CANCEL_BUSY_LABEL);
    assert.equal(copy.backLabel, controls.CANCEL_BACK_LABEL);

    assert.match(copy.body, /stops new work/);
    assert.match(copy.body, /fences attempts/);
    assert.match(copy.body, /does not undo or retry any external action/);
    assert.match(copy.body, /does not roll back/);
    assert.doesNotMatch(copy.body, /will (?:undo|retry|roll back|repeat|reverse)|restores? (?:the|any)/i);

    for (const text of [
      copy.body,
      controls.CANCEL_REQUESTED_MESSAGE,
      controls.CANCEL_CONFLICT_MESSAGE,
      controls.CANCEL_FAILED_MESSAGE,
    ]) {
      assert.doesNotMatch(text, /will be rolled back|rollback guaranteed|safe to retry|retry allowed/i);
    }
  });

  it("handles focus, Escape, backdrop dismissal and unmount guards", () => {
    const source = readFileSync(new URL("../src/pages/missions/controls.tsx", import.meta.url), "utf8");
    assert.match(source, /aria-haspopup="dialog"/);
    assert.match(source, /aria-expanded=\{confirming\}/);
    assert.match(source, /event\.key === "Escape"/);
    assert.match(source, /event\.target === event\.currentTarget/);
    assert.match(source, /dialogRef\.current\?\.focus\(\)/);
    assert.match(source, /trigger\.focus\(\)/);
    assert.match(source, /root\?\.focus\(\)/);
    assert.match(source, /button:not\(\[disabled\]\)/);
    assert.match(source, /mounted\.current = false/);
    assert.match(source, /isActive: \(\) => mounted\.current && missionIdRef\.current === targetId/);
    assert.match(source, /preventScroll: true/);
  });
});

describe("busy announcements and keyboard containment", () => {
  it("mounts an empty polite busy region in the dialog and announces busy once", () => {
    const quiet = renderDialog({ titleId: "t", bodyId: "b" });
    assert.match(quiet, /<span class="visually-hidden mission-controls-busy" role="status" aria-live="polite" aria-atomic="true"><\/span>/);
    assert.equal(quiet.match(/aria-live=/g)?.length ?? 0, 1);
    const busy = renderDialog({ busy: true, titleId: "t", bodyId: "b" });
    assert.match(busy, /<span class="visually-hidden mission-controls-busy" role="status" aria-live="polite" aria-atomic="true">Requesting cancellation…<\/span>/);
    assert.equal(busy.match(/aria-live=/g)?.length ?? 0, 1);
    assert.doesNotMatch(busy, /role="alert"|aria-live="assertive"/);
  });

  it("marks the trigger as a dialog control and groups the mission actions", () => {
    const markup = renderControls({}, { request: () => Promise.resolve({}) });
    assert.match(markup, /<div class="mission-controls"[^>]*role="group" aria-label="Mission actions"/);
    assert.match(markup, /<button[^>]*aria-haspopup="dialog"[^>]*aria-expanded="false"[^>]*type="button"[^>]*>Cancel mission<\/button>/);
    assert.match(markup, /<p class="status-message info mission-controls-status" role="status"><\/p>/);
    assert.doesNotMatch(markup, /role="alert"/);
  });

  it("keeps focus inside the dialog when busy and handles keys if focus is lost", () => {
    const source = readFileSync(new URL("../src/pages/missions/controls.tsx", import.meta.url), "utf8");
    assert.match(source, /if \(confirming && busy\) dialogRef\.current\?\.focus\(\)/);
    assert.match(source, /document\.addEventListener\("keydown", onDocumentKeyDown\)/);
    assert.match(source, /dialog\.contains\(document\.activeElement\)/);
    assert.match(source, /active === last \|\| active === dialog/);
    assert.match(source, /event\.shiftKey \? focusable\[focusable\.length - 1\] : focusable\[0\]/);
    assert.match(source, /role="group"/);
  });
});

describe("submitCancel", () => {
  it("sends one POST through cancelMission and refreshes only after success", async () => {
    const pendingResponse = deferred();
    const calls = [];
    const request = (path, body, method, options) => {
      calls.push({ path, body, method, options });
      return pendingResponse.promise;
    };
    const refreshed = [];
    const errorsSeen = [];
    const summary = mission({ status: "running" });
    const pending = controls.submitCancel({
      request,
      missionId: MISSION_ID,
      onRefresh: () => refreshed.push("refresh"),
      errors: error => errorsSeen.push(error),
    });

    assert.deepEqual(calls, [{
      path: `/colony/missions/${MISSION_ID}/cancel`,
      body: undefined,
      method: "POST",
      options: undefined,
    }]);
    assert.deepEqual(refreshed, [], "no refetch while the server has not answered");
    assert.deepEqual(errorsSeen, []);

    pendingResponse.resolve(summary);
    const outcome = await pending;
    assert.deepEqual(outcome, { kind: "requested", summary });
    assert.deepEqual(refreshed, ["refresh"]);
    assert.deepEqual(errorsSeen, []);
    assert.equal(calls.length, 1, "never a blind repeat");

    const status = controls.cancelOutcomeStatus(outcome.kind);
    assert.deepEqual(status, { tone: "ok", text: controls.CANCEL_REQUESTED_MESSAGE });
    assert.match(status.text, /^Cancellation requested/);
    assert.doesNotMatch(status.text, /\bcancelled\b/i, "does not claim an already terminal mission");
  });

  it("refetches on 409 with no extra POST and never calls errors", async () => {
    const conflict = new api.APIError(409, "conflict");
    const { calls, request } = rejecting(conflict);
    const refreshed = [];
    const errorsSeen = [];
    const outcome = await controls.submitCancel({
      request,
      missionId: MISSION_ID,
      onRefresh: () => refreshed.push("refresh"),
      errors: error => errorsSeen.push(error),
    });

    assert.equal(calls.length, 1);
    assert.equal(calls[0].path, `/colony/missions/${MISSION_ID}/cancel`);
    assert.equal(calls[0].method, "POST");
    assert.equal(outcome.kind, "conflict");
    assert.equal(outcome.error, conflict);
    assert.deepEqual(refreshed, ["refresh"]);
    assert.deepEqual(errorsSeen, [], "a handled conflict is not an error-sink failure");
    const status = controls.cancelOutcomeStatus(outcome.kind);
    assert.deepEqual(status, { tone: "info", text: controls.CANCEL_CONFLICT_MESSAGE });
    assert.doesNotMatch(status.text, /\bcancelled\b/i);
  });

  it("sends other failures to errors once and maps them to an inline failure status", async () => {
    for (const failure of [new api.APIError(500, "server error"), new api.APIError(422, "invalid"), new Error("offline")]) {
      const { calls, request } = rejecting(failure);
      const refreshed = [];
      const errorsSeen = [];
      const outcome = await controls.submitCancel({
        request,
        missionId: MISSION_ID,
        onRefresh: () => refreshed.push("refresh"),
        errors: error => errorsSeen.push(error),
      });
      assert.equal(outcome.kind, "failed");
      assert.equal(outcome.error, failure);
      assert.deepEqual(errorsSeen, [failure]);
      assert.deepEqual(refreshed, []);
      assert.equal(calls.length, 1);
      assert.deepEqual(controls.cancelOutcomeStatus(outcome.kind), {
        tone: "error",
        text: controls.CANCEL_FAILED_MESSAGE,
      });
    }
  });

  it("ignores late results after unmount or a stale mission change", async () => {
    for (const settle of ["resolve", "reject"]) {
      const pendingResponse = deferred();
      const calls = [];
      const request = path => {
        calls.push(path);
        return pendingResponse.promise;
      };
      let active = true;
      const refreshed = [];
      const errorsSeen = [];
      const pending = controls.submitCancel({
        request,
        missionId: MISSION_ID,
        onRefresh: () => refreshed.push("refresh"),
        errors: error => errorsSeen.push(error),
        isActive: () => active,
      });
      active = false;
      if (settle === "resolve") pendingResponse.resolve(mission());
      else pendingResponse.reject(new api.APIError(500, "boom"));
      const outcome = await pending;
      assert.equal(outcome, null, `${settle} after unmount is ignored`);
      assert.deepEqual(refreshed, []);
      assert.deepEqual(errorsSeen, []);
      assert.equal(calls.length, 1);
    }
  });
});
