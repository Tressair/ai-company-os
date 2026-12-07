import assert from "node:assert/strict";
import { test } from "node:test";
import { STEPS, outcome } from "./tressair-prototype.ts";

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
