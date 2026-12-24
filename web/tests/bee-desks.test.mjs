// The Media and news desks: what a title's state says, what can be asked for, votes and the front page.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { billboard, canRequest, jellyfinLink, requestWords, runtime, statusWords, trailerAddress } from "../src/lib/media-desk.ts";
import { lastChecked, layOut, nextVote } from "../src/lib/news-desk.ts";

describe("media desk", () => {
  it("asks only for what is missing", () => {
    assert.equal(canRequest({ type: "movie", status: "not requested" }), true);
    assert.equal(canRequest({ type: "movie", status: "available" }), false);
    const seasons = [{ number: 1, status: "available" }, { number: 2, status: "not requested" }];
    assert.equal(canRequest({ type: "tv", status: "partly available", seasons }), true);
    assert.equal(canRequest({ type: "tv", status: "partly available", seasons: seasons.slice(0, 1) }), false);
  });
  it("words a request by how far it got", () => {
    const words = (request, library = null, progress = null) => requestWords({ request, library, progress }).text;
    assert.equal(words("waiting for approval"), "Waiting for approval");
    assert.equal(words("approved", "processing", 42), "Downloading, 42%");
    assert.equal(words("approved", "available", 100), "In the library");
    assert.equal(words("approved", "processing"), "Looking for a copy");
    assert.equal(words("failed"), "Failed");
    assert.equal(statusWords("not requested"), null);
  });
  it("opens with a title the house doesn't have", () => {
    const title = (tmdb_id, status, backdrop = "/b") => ({ tmdb_id, status, backdrop });
    assert.equal(billboard([title(1, "available"), title(2, "not requested", null), title(3, "not requested")]).tmdb_id, 3);
    assert.equal(billboard([title(1, "available")]).tmdb_id, 1);
    assert.equal(billboard([]), null);
  });
  it("builds links and times", () => {
    assert.equal(runtime(155), "2 h 35 min");
    assert.equal(runtime(120), "2 h");
    assert.equal(runtime(null), null);
    assert.equal(jellyfinLink("https://jf.example", "a b"), "https://jf.example/web/#/details?id=a%20b");
    assert.equal(jellyfinLink(null, "x"), null);
    assert.ok(trailerAddress("a/b").startsWith("https://www.youtube-nocookie.com/embed/a%2Fb?"));
  });
});

describe("news desk", () => {
  const story = (id, image = false) => ({ id, image });
  it("takes a vote back when it is pressed again", () => {
    assert.deepEqual([nextVote(0, 1), nextVote(1, 1), nextVote(1, -1), nextVote(-1, -1)], [1, 0, -1, 0]);
  });
  it("leads with the first top story that has a picture and loses none", () => {
    const { lead, beside, rest } = layOut([story(1), story(2, true), story(3), story(4), story(5), story(6)]);
    assert.equal(lead.id, 2);
    assert.deepEqual([...beside, ...rest].map(item => item.id), [1, 3, 4, 5, 6]);
    assert.equal(layOut([1, 2, 3, 4].map(id => story(id))).lead.id, 1);
    assert.equal(layOut([story(1, true)]).lead, null);
  });
  it("knows the newest check", () => {
    assert.equal(lastChecked([{ checked_at: null }, { checked_at: "2026-12-22T09:00:00Z" }, { checked_at: "2026-12-22T08:00:00Z" }]), "2026-12-22T09:00:00Z");
    assert.equal(lastChecked([]), null);
  });
});
