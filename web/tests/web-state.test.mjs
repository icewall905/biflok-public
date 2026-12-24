// Retirement browser-state contract: canonical Biflok keys and caches only.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import { after, before, describe, it } from "node:test";
import { createServer } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));
let server;
let storage;

before(async () => {
  server = await createServer({
    root,
    configFile: false,
    logLevel: "error",
    appType: "custom",
    server: { middlewareMode: true, ws: false },
    optimizeDeps: { noDiscovery: true, include: [] },
  });
  storage = await server.ssrLoadModule("/src/lib/storage.ts");
});

after(async () => {
  await server.close();
});

function memoryStorage(initial = {}) {
  const values = new Map(Object.entries(initial));
  return {
    values,
    getItem: key => values.has(key) ? values.get(key) : null,
    setItem: (key, value) => { values.set(key, String(value)); },
    removeItem: key => { values.delete(key); },
  };
}

describe("canonical browser storage keys", () => {
  it("uses only Biflok's canonical keys", () => {
    assert.deepEqual(storage.STORAGE_KEYS, {
      theme: "biflok.theme",
      speakReplies: "biflok.speakReplies",
      speechVoice: "biflok.speechVoice",
      turnsFilters: "biflok.turns.filters",
      locale: "biflok.locale",
    });
  });

  it("reads, writes and removes only the canonical key", () => {
    const store = memoryStorage({ "biflok.theme": "dark" });
    assert.equal(storage.readStorageValue(store, storage.STORAGE_KEYS.theme), "dark");
    storage.writeStorageValue(store, storage.STORAGE_KEYS.theme, "light");
    assert.equal(store.getItem("biflok.theme"), "light");
    assert.equal(storage.readStorageValue(store, storage.STORAGE_KEYS.speechVoice), null);
    storage.removeStorageValue(store, storage.STORAGE_KEYS.theme);
    assert.equal(store.values.size, 0);
  });

  it("does not read or migrate any retired storage key", () => {
    const store = memoryStorage({ "retinue.theme": "dark", "retinue.speakReplies": "true" });
    assert.equal(storage.readStorageValue(store, storage.STORAGE_KEYS.theme), null);
    assert.equal(storage.readStorageValue(store, storage.STORAGE_KEYS.speakReplies), null);
    assert.equal(store.getItem("biflok.theme"), null);
  });


  it("simulates the bridge/cutover copy and retirement rollback without losing the old key", () => {
    const store = memoryStorage({ "retinue.theme": "dark", "retinue.speakReplies": "true" });
    // Cutover wrote the canonical copy and left the legacy key for rollback.
    storage.writeStorageValue(store, storage.STORAGE_KEYS.theme, "dark");
    storage.writeStorageValue(store, storage.STORAGE_KEYS.speakReplies, "true");
    assert.equal(storage.readStorageValue(store, storage.STORAGE_KEYS.theme), "dark");
    assert.equal(storage.readStorageValue(store, storage.STORAGE_KEYS.speakReplies), "true");
    assert.equal(store.getItem("retinue.theme"), "dark");
    assert.equal(store.getItem("retinue.speakReplies"), "true");
    // A rollback to the old bundle would still find the untouched legacy keys.
    assert.equal(store.getItem("retinue.theme"), "dark");
    // Retirement updates only the canonical key and never recreates a retired key.
    storage.writeStorageValue(store, storage.STORAGE_KEYS.theme, "light");
    assert.equal(store.getItem("biflok.theme"), "light");
    assert.equal(store.getItem("retinue.theme"), "dark");
  });

  it("is wired into the current console preference and session handoff code", () => {
    const main = readFileSync(new URL("../src/main.tsx", import.meta.url), "utf8");
    const themes = readFileSync(new URL("../src/lib/themes.ts", import.meta.url), "utf8");
    const voice = readFileSync(new URL("../src/chat/voice.ts", import.meta.url), "utf8");
    const voiceMode = readFileSync(new URL("../src/chat/voice-mode.tsx", import.meta.url), "utf8");
    const turns = readFileSync(new URL("../src/monitor/turns.tsx", import.meta.url), "utf8");
    assert.match(themes, /readStorageValue\(localStorage, STORAGE_KEYS\.theme\)/);
    assert.match(main, /writeStorageValue\(localStorage, STORAGE_KEYS\.theme/);
    assert.match(voice, /SPEAK_REPLIES_KEY = STORAGE_KEYS\.speakReplies/);
    assert.match(voice, /VOICE_KEY = STORAGE_KEYS\.speechVoice/);
    assert.match(voiceMode, /readStorageValue\(localStorage, STORAGE_KEYS\.speechVoice\)/);
    assert.match(voiceMode, /writeStorageValue\(localStorage, STORAGE_KEYS\.speakReplies/);
    assert.match(turns, /writeStorageValue\(sessionStorage, STORAGE_KEYS\.turnsFilters/);
    assert.match(turns, /readStorageValue\(sessionStorage, STORAGE_KEYS\.turnsFilters\)/);
  });
});

describe("service worker shell cache", () => {
  it("keeps the Biflok shell and removes every other cache on activation", async () => {
    const source = readFileSync(new URL("../public/sw.js", import.meta.url), "utf8");
    assert.match(source, /const SHELL = "biflok-shell-v1";/);
    assert.doesNotMatch(source, /retinue|bifolk/i);
    const listeners = {};
    const opened = [];
    const deleted = [];
    const cache = { addAll: async () => undefined };
    const context = {
      self: {
        addEventListener: (event, handler) => { listeners[event] = handler; },
        skipWaiting: () => Promise.resolve(),
        clients: { claim: () => Promise.resolve() },
        location: { origin: "https://fixture.test" },
      },
      caches: {
        open: async name => { opened.push(name); return cache; },
        keys: async () => ["biflok-shell-v1", "old-shell-v1", "stale-v0"],
        delete: async name => { deleted.push(name); return true; },
      },
      URL,
      fetch: async () => ({ ok: true }),
    };
    vm.runInNewContext(source, context);
    let installed;
    listeners.install({ waitUntil: promise => { installed = promise; } });
    await installed;
    assert.deepEqual(opened, ["biflok-shell-v1"]);
    let activated;
    listeners.activate({ waitUntil: promise => { activated = promise; } });
    await activated;
    assert.deepEqual(deleted.sort(), ["old-shell-v1", "stale-v0"]);
  });
});
