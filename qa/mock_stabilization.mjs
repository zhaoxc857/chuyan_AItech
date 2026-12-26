// Offline mock regression: node qa/mock_stabilization.mjs
// Reads real TypeScript modules/JSON fixtures; all state and answers are synthetic.
// No server, browser, network, emitted build files, or on-disk localStorage.
import assert from "node:assert/strict";
import { webcrypto } from "node:crypto";
import { existsSync, readFileSync, statSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, extname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { createContext, Script } from "node:vm";

const desktopDir = fileURLToPath(new URL("../apps/desktop/", import.meta.url));
const sourceDir = join(desktopDir, "src");
const ts = createRequire(join(desktopDir, "package.json"))("typescript");

function memoryStorage() {
  const values = new Map();
  return {
    getItem: (key) => values.get(String(key)) ?? null,
    setItem: (key, value) => { values.set(String(key), String(value)); },
    removeItem: (key) => { values.delete(String(key)); },
    clear: () => { values.clear(); },
  };
}

function loadMock(storage = memoryStorage()) {
  const context = createContext({ localStorage: storage, crypto: webcrypto, console, URLSearchParams });
  const modules = new Map();

  // Only the import forms used by these mocks: @/* -> src/* (tsconfig.json),
  // relative TypeScript modules, and JSON fixtures. No package/network fallback.
  function load(specifier, importer = join(sourceDir, "entry.ts")) {
    let base;
    if (specifier.startsWith("@/")) base = resolve(sourceDir, specifier.slice(2));
    else if (specifier.startsWith(".")) base = resolve(dirname(importer), specifier);
    else throw new Error(`Unsupported mock import: ${specifier} from ${importer}`);
    const filename = [base, `${base}.ts`, `${base}.json`, join(base, "index.ts")]
      .find((candidate) => existsSync(candidate) && statSync(candidate).isFile());
    if (!filename) throw new Error(`Cannot resolve ${specifier} from ${importer}`);
    if (modules.has(filename)) return modules.get(filename).exports;
    const module = { exports: {} };
    modules.set(filename, module);
    const source = readFileSync(filename, "utf8");
    if (extname(filename) === ".json") {
      module.exports = JSON.parse(source);
    } else {
      const compiled = ts.transpileModule(source, {
        fileName: filename,
        compilerOptions: {
          target: ts.ScriptTarget.ES2022,
          module: ts.ModuleKind.CommonJS,
          esModuleInterop: true,
        },
        reportDiagnostics: true,
      });
      const errors = (compiled.diagnostics ?? []).filter((d) => d.category === ts.DiagnosticCategory.Error);
      if (errors.length) {
        throw new Error(errors.map((d) => ts.flattenDiagnosticMessageText(d.messageText, "\n")).join("\n"));
      }
      const run = new Script(
        `(function(require, module, exports, __filename, __dirname) {\n${compiled.outputText}\n})`,
        { filename },
      ).runInContext(context);
      run((request) => load(request, filename), module, module.exports, filename, dirname(filename));
    }
    return module.exports;
  }

  const db = load("@/lib/mock/db");
  return { storage, db, buildProgress: load("@/lib/mock/handlers").buildProgress };
}

function reportedSession(runtime, { fallbackAt = null, turnCount = runtime.db.MAX_COMPLETED_TURNS } = {}) {
  const { db, storage, principal } = runtime;
  const session = db.createSession(principal.id, "text");
  for (let ordinal = 1; ordinal <= turnCount; ordinal += 1) {
    if (ordinal === fallbackAt) storage.setItem("career-sim.mock.fallback", "1");
    const turn = db.createTurn(session, `离线验收合成作答，第 ${ordinal} 轮。先核对影响与截止，再说明待验证事项、负责人和下次更新时间。`);
    db.completeTurn(session.sessionId, turn.turnId);
  }
  // Invoke the public workers synchronously; no timers. Short synthetic sessions
  // intentionally exercise persisted partial/insufficient reports, not route guards.
  db.submitSession(session);
  db.finishScore(session.sessionId);
  assert.equal(session.state, "REPORT_READY", "fixture must have a real generated report");
  const stamp = new Date(Date.UTC(2026, 0, ++runtime.fixtureIndex, 12)).toISOString();
  session.createdAt = stamp;
  session.updatedAt = stamp;
  session.expiresAt = new Date(Date.parse(stamp) + db.SESSION_MINUTES * 60_000).toISOString();
  session.report.generatedAt = stamp;
  return session;
}

function persisted(runtime) {
  runtime.db.saveState();
  // A new VM/module cache forces getState() to deserialize localStorage, instead
  // of accidentally testing only the original module's in-memory session objects.
  return loadMock(runtime.storage);
}

function pointIds(progress) {
  return Array.from(progress.series, (series) => Array.from(series.points, (point) => point.sessionId))
    .flat().sort();
}

function assertPoints(progress, sessions) {
  assert.deepEqual(pointIds(progress), sessions.map((session) => session.sessionId).sort(),
    "trend must contain exactly the eligible sessions");
  assert.equal(progress.baseline, null, "simulated sessions must never set a formal baseline");
  for (const series of progress.series) assert.equal(series.assessmentMode, "simulated");
}

function assertIncomparable(progress, session, reason) {
  const entries = Array.from(progress.incomparable).filter((entry) => entry.sessionId === session.sessionId);
  assert.equal(entries.length, 1, "excluded report must have exactly one incomparable entry");
  assert.equal(entries[0].reason, reason);
}

function legacyFlag(session, flag) {
  if (flag === undefined) delete session.report.comparisonKey.scriptFallbackUsed;
  else session.report.comparisonKey.scriptFallbackUsed = flag;
  // Deliberately stale comparison metadata: exclusion must not rely on these.
  session.report.comparisonKey.comparable = true;
  delete session.report.comparisonKey.incomparableReason;
}

let passed = 0;
let failed = 0;
function test(name, body) {
  try {
    const runtime = loadMock();
    runtime.db.resetState();
    runtime.principal = runtime.db.createPrincipal("account", "qa_offline_regression", "qa-only-synthetic-password");
    runtime.fixtureIndex = 0;
    body(runtime);
    passed += 1;
    console.log(`PASS ${name}`);
  } catch (error) {
    failed += 1;
    console.error(`FAIL ${name}\n${error.stack ?? error}`);
  }
}

test("the displayed mock question is the one answered and reviewed, including across phases", ({ db, principal }) => {
  const session = db.createSession(principal.id, "text");
  const detail = () => db.toSessionDetail(session, principal.kind);
  const questions = new Set();
  let shown = session.opening.roleText;
  for (let n = 1; n <= db.MAX_COMPLETED_TURNS; n++) {
    const current = detail().nextQuestion;
    assert.equal(current?.text, shown);
    assert.ok(!questions.has(shown), "a new turn must not repeat the same phase template");
    questions.add(shown);
    const turn = db.createTurn(session, "合成作答，先核实交付范围。");
    assert.equal(turn.question.text, shown);
    assert.equal(turn.question.probeKey, current.probeKey);
    assert.equal(detail().nextQuestion, undefined, "no new question while the response is pending");
    db.completeTurn(session.sessionId, turn.turnId);
    const latest = detail().recentTurns.at(-1);
    assert.equal(latest.question.text, shown);
    shown = latest.roleReply.text;
    if (n < 4) assert.doesNotMatch(shown, /周五/, "do not disclose the deadline early");
    if (n === 4) assert.match(shown, /周五/);
  }
  assert.match(shown, /结束/);
  assert.equal(detail().nextQuestion, undefined);
  assert.ok(!detail().allowedActions.includes("create_turn"));
});

test("discarding the first recording retains the opening question and early submission hides the next prompt", ({ db, principal }) => {
  const session = db.createSession(principal.id, "voice");
  const detail = () => db.toSessionDetail(session, principal.kind);
  const first = db.createVoiceTurn(session);
  db.discardVoiceTurn(session, first);
  assert.equal(detail().nextQuestion?.text, session.opening.roleText);
  while (!detail().allowedActions.includes("submit")) {
    assert.ok(session.turns.length <= db.MAX_COMPLETED_TURNS, "submission should become available before the limit");
    const current = detail().nextQuestion;
    assert.ok(current);
    const again = db.createVoiceTurn(session);
    assert.equal(again.question.text, current.text);
    db.confirmVoiceTurn(session, again, "我先核实影响范围。", "typed_recovery");
    db.completeTurn(session.sessionId, again.turnId);
  }
  assert.ok(detail().allowedActions.includes("create_turn"));
  assert.equal(detail().nextQuestion?.text, detail().recentTurns.at(-1).roleReply.text);
  db.submitSession(session);
  assert.equal(detail().nextQuestion, undefined);
});

test("complete mock report appears as one demo point without a formal baseline", (runtime) => {
  const session = reportedSession(runtime);
  assert.equal(session.report.quality, "complete");
  assert.equal(session.latestRoleMode, "model");
  assert.ok(session.turns.every((turn) => turn.roleMode === "model" && turn.question.source === "model"));
  assert.equal(session.report.comparisonKey.scriptFallbackUsed, false);
  assert.equal(session.report.comparisonKey.comparable, true);
  const reloaded = persisted(runtime);
  const progress = reloaded.buildProgress(runtime.principal.id);
  assertPoints(progress, [session]);
  assert.equal(progress.series.length, 1);
  assert.equal(progress.series[0].points[0].overallScore, session.report.overallScore);
  assert.equal(progress.incomparable.length, 0);
});

test("report remembers an earlier fallback after the latest turn returns to model", (runtime) => {
  const session = reportedSession(runtime, { fallbackAt: 2 });
  assert.equal(session.turns[1].roleMode, "script_fallback", "fixture must really exercise fallback");
  assert.equal(session.turns.at(-1).roleMode, "model");
  assert.equal(session.latestRoleMode, "model");
  const reloaded = persisted(runtime);
  const saved = reloaded.db.getState().sessions[session.sessionId];
  assert.equal(saved.latestRoleMode, "model");
  assert.equal(reloaded.db.buildReport(saved).comparisonKey.scriptFallbackUsed, true);
});

test("discarded fallback is ignored when rebuilding the report from completed turns", (runtime) => {
  const session = reportedSession(runtime, { fallbackAt: 2 });
  assert.equal(session.report.comparisonKey.scriptFallbackUsed, true);
  session.turns[1].state = "DISCARDED";
  const reloaded = persisted(runtime);
  assert.equal(reloaded.db.buildReport(reloaded.db.getState().sessions[session.sessionId])
    .comparisonKey.scriptFallbackUsed, false);
  // The original report still carries its frozen flag until it is rebuilt.
  const original = reloaded.buildProgress(runtime.principal.id);
  assertPoints(original, []);
  assertIncomparable(original, session, "script_fallback_affected");
});

test("legacy flag=false and discarded fallback alone do not exclude completed work", (runtime) => {
  const session = reportedSession(runtime, { fallbackAt: 2 });
  assert.equal(session.turns[1].roleMode, "script_fallback");
  session.turns[1].state = "DISCARDED";
  legacyFlag(session, false);
  const progress = persisted(runtime).buildProgress(runtime.principal.id);
  assertPoints(progress, [session]);
  assert.equal(progress.incomparable.length, 0);
});

for (const { name, flag, fallbackAt, change } of [
  { name: "legacy flag=false with an earlier fallback", flag: false, fallbackAt: 2 },
  { name: "legacy missing flag with an earlier fallback", flag: undefined, fallbackAt: 2 },
  { name: "flag=true without any persisted turns", flag: true,
    change: (session) => { session.turns = []; } },
]) {
  test(`progress excludes ${name}`, (runtime) => {
    const affected = reportedSession(runtime, { fallbackAt });
    change?.(affected);
    legacyFlag(affected, flag);
    assert.equal(affected.report.quality, "complete");
    assert.equal(affected.latestRoleMode, "model");
    const healthy = reportedSession(runtime);
    const progress = persisted(runtime).buildProgress(runtime.principal.id);
    assertPoints(progress, [healthy]);
    assertIncomparable(progress, affected, "script_fallback_affected");
  });
}

test("a missing fallback flag without completed fallback evidence is still unverified", (runtime) => {
  const session = reportedSession(runtime);
  legacyFlag(session, undefined);
  const progress = persisted(runtime).buildProgress(runtime.principal.id);
  assertPoints(progress, []);
  assertIncomparable(progress, session, "different_provider_profile");
});

test("partial and insufficient reports enter neither trend nor baseline", (runtime) => {
  const partial = reportedSession(runtime, { turnCount: 3 });
  const insufficient = reportedSession(runtime, { turnCount: 0 });
  assert.equal(partial.report.quality, "partial");
  assert.equal(insufficient.report.quality, "insufficient");
  const healthy = reportedSession(runtime);
  const reloaded = persisted(runtime);
  const progress = reloaded.buildProgress(runtime.principal.id);
  assertPoints(progress, [healthy]);
  assertIncomparable(progress, partial, "quality_not_complete");
  assertIncomparable(progress, insufficient, "quality_not_complete");
  for (const session of [partial, insufficient]) {
    assert.equal(session.report.overallScore, null);
    const missing = session.report.dimensions.filter((dim) => dim.status === "not_observed");
    assert.ok(missing.length > 0);
    const { recommendations } = reloaded.buildProgress(runtime.principal.id, session.sessionId);
    // Match growth.py and growth-insights.test.mjs: an excluded session gets no
    // recommendations. Only the empty history view can suggest need_measurement.
    assert.deepEqual(Array.from(recommendations), []);
    for (const dim of missing) {
      assert.equal(dim.score, null, "unobserved dimensions have no numeric score");
    }
  }
  const selected = reloaded.buildProgress(runtime.principal.id, healthy.sessionId);
  const available = selected.recommendations.filter((item) => item.status === "available");
  assert.ok(available.length > 0, "fixture must include a weak observation");
  for (const rec of available) {
    assert.ok(healthy.report.criteria.some((criterion) =>
      criterion.code === rec.criterionCode && criterion.status === "observed" && criterion.level <= 3),
    "recommendations must reference a weak observation from the selected session");
  }
});

test("DELETING sessions are absent from trend, baseline and incomparable", (runtime) => {
  const deleting = reportedSession(runtime);
  runtime.db.deleteSession(deleting);
  const healthy = reportedSession(runtime);
  const progress = persisted(runtime).buildProgress(runtime.principal.id);
  assertPoints(progress, [healthy]);
  assert.ok(!Array.from(progress.incomparable).some((entry) => entry.sessionId === deleting.sessionId));
});

test("demo series skips earlier flag-only and persisted-turn fallback records", (runtime) => {
  const flagOnly = reportedSession(runtime);
  flagOnly.turns = [];
  legacyFlag(flagOnly, true);
  const oldReport = reportedSession(runtime, { fallbackAt: 2 });
  legacyFlag(oldReport, false);
  const firstHealthy = reportedSession(runtime);
  const laterHealthy = reportedSession(runtime);
  const progress = persisted(runtime).buildProgress(runtime.principal.id);
  assertPoints(progress, [firstHealthy, laterHealthy]);
  assert.equal(progress.series.length, 1);
  assert.deepEqual(Array.from(progress.series[0].points, (point) => point.sessionId),
    [firstHealthy.sessionId, laterHealthy.sessionId], "demo points remain chronological");
  assertIncomparable(progress, flagOnly, "script_fallback_affected");
  assertIncomparable(progress, oldReport, "script_fallback_affected");
});

test("baseline is null when every complete report is fallback-affected", (runtime) => {
  const affected = reportedSession(runtime, { fallbackAt: 2 });
  legacyFlag(affected, false);
  const flagOnly = reportedSession(runtime);
  flagOnly.turns = [];
  legacyFlag(flagOnly, true);
  const progress = persisted(runtime).buildProgress(runtime.principal.id);
  assertPoints(progress, []);
  assert.equal(progress.baseline, null);
  assertIncomparable(progress, affected, "script_fallback_affected");
  assertIncomparable(progress, flagOnly, "script_fallback_affected");
});

test("same-name groups split by frozen configuration, not by display name", (runtime) => {
  const first = reportedSession(runtime);
  const same = reportedSession(runtime);
  const variants = [];
  for (const field of ["rubricVersion", "scorerPolicyVersion", "promptVersion", "providerProfileId", "judgeModelId"]) {
    const session = reportedSession(runtime);
    const key = session.report.comparisonKey;
    key[field] = typeof key[field] === "number" ? key[field] + 1 : `${key[field]}-qa-other`;
    if (field in session.report.generatedBy) session.report.generatedBy[field] = key[field];
    variants.push(session);
  }
  const otherRelease = reportedSession(runtime);
  otherRelease.releaseId = webcrypto.randomUUID();
  otherRelease.report.releaseId = otherRelease.releaseId;
  variants.push(otherRelease);
  for (const session of variants) {
    assert.equal(session.scenarioStableKey, first.scenarioStableKey);
    assert.equal(session.scenarioTitle, first.scenarioTitle);
    assert.equal(session.report.comparisonKey.comparisonGroup, first.report.comparisonKey.comparisonGroup);
  }
  const reloaded = persisted(runtime);
  const progress = reloaded.buildProgress(runtime.principal.id);
  assertPoints(progress, [first, same, ...variants]);
  assert.equal(progress.series.length, 1 + variants.length);
  assert.equal(new Set(Array.from(progress.series, (series) => series.seriesId)).size, progress.series.length,
    "same-name frozen groups must have distinct series IDs");
  const shared = Array.from(progress.series).find((series) => series.points.some((point) => point.sessionId === first.sessionId));
  assert.deepEqual(Array.from(shared.points, (point) => point.sessionId).sort(), [first.sessionId, same.sessionId].sort(),
    "equal frozen configurations must still share one series");
  for (const session of variants) {
    const group = Array.from(progress.series).find((series) => series.points.some((point) => point.sessionId === session.sessionId));
    assert.equal(group.points.length, 1, "different frozen configurations must not be merged");
  }
  const again = reloaded.buildProgress(runtime.principal.id);
  assert.deepEqual(Array.from(again.series, (series) => series.seriesId), Array.from(progress.series, (series) => series.seriesId),
    "series IDs must be stable across reads");
});

console.log(`\nSummary: ${passed + failed} tests, ${passed} passed, ${failed} failed.`);
process.exitCode = failed === 0 ? 0 : 1;
