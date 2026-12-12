import assert from "node:assert/strict";
import { test } from "node:test";
import { SCENARIOS, STEPS, briefAllowed, outcome } from "./tressair-prototype.ts";

const indexOf = (key) => STEPS.findIndex((step) => step.key === key);

test("both independent reviews pass before the founder decision becomes pending", () => {
  const pending = outcome("pending");
  assert.equal(pending.current, "decision");
  assert.equal(pending.phase(indexOf("margin")), "done");
  assert.equal(pending.phase(indexOf("claims")), "done");
  assert.equal(pending.phase(indexOf("decision")), "pending");
  assert.match(pending.brief, /F-01 and C-01/);
  assert.ok(!pending.founderAccepted);
});

for (const [scenario, step, reason, phase] of [
  ["missing", "sourcing", "evidence", "blocked"],
  ["rejected", "claims", "review", "failed"],
  ["budget", "demand", "budget", "blocked"],
]) {
  test(`${scenario} stops at ${step} and keeps the founder decision waiting`, () => {
    const result = outcome(scenario);
    assert.equal(result.current, step);
    assert.equal(result.hold.reason, reason);
    assert.equal(result.phase(indexOf(step)), phase);
    assert.equal(result.phase(indexOf("decision")), "waiting");
    assert.equal(result.brief, undefined);
    assert.ok(!result.founderAccepted);
  });
}

test("the failed claims fixture supplies the wording that caused the failure", () => {
  const result = outcome("rejected");
  assert.match(result.evidence(STEPS[indexOf("assessment")]), /reduces breakage/);
  assert.match(result.hold.detail, /without supporting evidence/);
});

test("an accepted practice sample has no current step and no pending decision", () => {
  const result = outcome("accepted");
  assert.equal(result.current, null);
  assert.equal(result.founderAccepted, true);
  assert.deepEqual(STEPS.map((_, index) => result.phase(index)), STEPS.map(() => "done"));
});

test("a revised assessment voids both earlier verdicts and holds the founder brief", () => {
  const result = outcome("revised");
  assert.equal(result.revision, 2);
  assert.equal(result.current, "margin");
  assert.equal(result.phase(indexOf("assessment")), "done");
  assert.equal(result.phase(indexOf("margin")), "stale");
  assert.equal(result.phase(indexOf("claims")), "stale");
  assert.equal(result.phase(indexOf("decision")), "waiting");
  assert.equal(result.brief, undefined);
  assert.match(result.evidence(STEPS[indexOf("assessment")]), /Revision 2/);
});

test("the brief needs every review passed on the current revision", () => {
  const pass1 = { revision: 1, verdict: "pass" };
  assert.equal(briefAllowed(1, { margin: pass1, claims: pass1 }), true);
  assert.equal(briefAllowed(2, { margin: pass1, claims: pass1 }), false);
  assert.equal(briefAllowed(2, { margin: { revision: 2, verdict: "pass" }, claims: pass1 }), false);
  assert.equal(briefAllowed(1, { margin: pass1, claims: { revision: 1, verdict: "fail" } }), false);
  assert.equal(briefAllowed(1, { margin: pass1 }), false);
});

test("an accepted sample cannot carry its decision across an assessment edit", () => {
  const prior = SCENARIOS.accepted;
  try {
    SCENARIOS.accepted = { ...prior, revision: 2 };
    const result = outcome("accepted");
    assert.ok(!result.founderAccepted);
    assert.equal(result.brief, undefined);
    assert.equal(result.current, "margin");
    assert.equal(result.phase(indexOf("decision")), "waiting");
    assert.doesNotMatch(result.summary, /accepted/);
    const pass = { revision: 2, verdict: "pass" };
    SCENARIOS.accepted = { ...prior, revision: 2, reviews: { margin: pass, claims: pass } };
    assert.equal(outcome("accepted").founderAccepted, false);
    assert.equal(outcome("accepted").current, "decision");
  } finally {
    SCENARIOS.accepted = prior;
  }
});
