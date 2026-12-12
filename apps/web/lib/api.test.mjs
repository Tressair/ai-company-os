import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { ApiError, api, duration, timeAgo, toDate, usd } from "./api.ts";

const realFetch = globalThis.fetch;
afterEach(() => {
  globalThis.fetch = realFetch;
  delete globalThis.window;
});

function respond(status, body, statusText = "") {
  globalThis.fetch = async (url, init) => {
    respond.last = { url, init };
    const text = typeof body === "string" ? body : JSON.stringify(body);
    return new Response(text, { status, statusText });
  };
}

test("timestamps without a zone are read as UTC", () => {
  assert.equal(toDate("2026-12-12T06:30:00").toISOString(), "2026-12-12T06:30:00.000Z");
  assert.equal(toDate("2026-12-12T06:30:00Z").toISOString(), "2026-12-12T06:30:00.000Z");
  assert.equal(toDate("2026-12-12T07:30:00+01:00").toISOString(), "2026-12-12T06:30:00.000Z");
});

test("timeAgo rounds to the nearest unit and never goes negative", () => {
  const ago = (seconds) => new Date(Date.now() - seconds * 1000).toISOString();
  assert.equal(timeAgo(ago(10)), "just now");
  assert.equal(timeAgo(new Date(Date.now() + 60_000).toISOString()), "just now");
  assert.equal(timeAgo(ago(600)), "10 min ago");
  assert.equal(timeAgo(ago(7200)), "2 h ago");
  assert.equal(timeAgo(ago(3 * 86400)), "3 d ago");
});

test("usd and duration format money and time", () => {
  assert.equal(usd(1.5), "$1.50");
  assert.equal(usd(null), "$0.00");
  assert.equal(usd(0.03851, 4), "$0.0385");
  assert.equal(duration(null), "—");
  assert.equal(duration(45), "45 s");
  assert.equal(duration(600), "10 min");
  assert.equal(duration(7200), "2.0 h");
});

test("api sends JSON through the /api proxy with the session cookie", async () => {
  respond(200, { ok: true });
  assert.deepEqual(await api("/ops/schedules", { method: "POST", json: { enabled: true } }), { ok: true });
  assert.equal(respond.last.url, "/api/ops/schedules");
  assert.equal(respond.last.init.credentials, "same-origin");
  assert.equal(respond.last.init.cache, "no-store");
  assert.equal(respond.last.init.headers["Content-Type"], "application/json");
  assert.equal(respond.last.init.body, '{"enabled":true}');
});

test("api leaves the body and content type off when there is no JSON", async () => {
  respond(200, []);
  await api("/jobs");
  assert.equal(respond.last.init.body, undefined);
  assert.equal(respond.last.init.headers["Content-Type"], undefined);
});

test("api errors carry the API's detail message", async () => {
  respond(409, { detail: "Schedule is already running" });
  await assert.rejects(api("/ops/schedules/x"), (error) => {
    assert.ok(error instanceof ApiError);
    assert.equal(error.status, 409);
    assert.equal(error.message, "Schedule is already running");
    return true;
  });
});

test("api joins validation errors and falls back to the status text", async () => {
  respond(422, { detail: [{ msg: "field required" }, { msg: "too long" }] });
  await assert.rejects(api("/x"), { message: "field required; too long" });
  respond(500, "not json", "Internal Server Error");
  await assert.rejects(api("/x"), { status: 500, message: "Internal Server Error" });
});

test("a 401 sends the browser to the sign-in page, except on the sign-in page itself", async () => {
  globalThis.window = { location: { pathname: "/operations", href: "/operations" } };
  respond(401, { detail: "Not signed in" });
  await assert.rejects(api("/x"), { status: 401 });
  assert.equal(globalThis.window.location.href, "/login");

  globalThis.window = { location: { pathname: "/login", href: "/login" } };
  respond(401, { detail: "Not signed in" });
  await assert.rejects(api("/x"), { status: 401 });
  assert.equal(globalThis.window.location.href, "/login");
});
