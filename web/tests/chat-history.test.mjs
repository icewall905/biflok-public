import assert from "node:assert/strict";
import test from "node:test";
import { lastTurn, laterTurns, openingThread } from "../src/chat/history.ts";

const stored = (turn, channel, role, content) => ({ id: `${turn}:${role}`, turn, at: "2026-12-22T09:00:00+00:00", channel, role, content });
const thread = {
  next_before: null,
  messages: [
    stored(4, "console", "user", "Typed"), stored(4, "console", "assistant", "Reply"),
    stored(6, "voice", "user", "Lamp on"), stored(6, "voice", "assistant", "Done"),
  ],
};

test("the opening thread keeps typed and recognised voice turns in order", () => {
  assert.deepEqual(openingThread(thread).map(m => [m.channel, m.content]),
    [["console", "Typed"], ["console", "Reply"], ["voice", "Lamp on"], ["voice", "Done"]]);
});

test("a refresh adds only newer turns that were not typed in this chat", () => {
  const later = { next_before: null, messages: [...thread.messages,
    stored(7, "console", "user", "Typed here"), stored(8, "voice", "user", "Music off")] };
  const shown = openingThread(thread);
  assert.equal(lastTurn(shown), 6);
  assert.deepEqual(laterTurns(later, lastTurn(shown)).map(m => m.content), ["Music off"]);
  assert.equal(lastTurn([{ role: "user", content: "local" }]), 0);
});
