import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, utimesSync, writeFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { checkBackendFreshness } from "../check-backend-freshness.mjs";

const desktopRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const repoRoot = path.resolve(desktopRoot, "..", "..");
const platformDir = path.join(repoRoot, "services", "platform");
const contentDir = path.join(repoRoot, "content");

function populateCompleteDist(distDir) {
  const futureTime = new Date(Date.now() + 60 * 60 * 1000);
  const write = (rel, content = "stub") => {
    const full = path.join(distDir, rel);
    mkdirSync(path.dirname(full), { recursive: true });
    writeFileSync(full, content);
    utimesSync(full, futureTime, futureTime);
  };

  write("career-sim.exe", "MZ");
  write("alembic.ini", "[alembic]\n");
  write(path.join("contracts", "enums.json"), "{}");
  write(path.join("contracts", "engagement.json"), readFileSync(path.join(repoRoot, "contracts", "engagement.json")));
  write(path.join("postgres", "bin", "initdb.exe"), "MZ");

  const catalogRaw = readFileSync(path.join(contentDir, "catalog.json"), "utf8");
  write(path.join("content", "catalog.json"), catalogRaw);
  const catalog = JSON.parse(catalogRaw);
  for (const pack of catalog.packs) {
    const manifest = readFileSync(path.join(contentDir, pack.path));
    write(path.join("content", pack.path), manifest);
    for (const name of Object.values(JSON.parse(manifest.toString("utf8")).parts)) {
      const rel = path.join(path.dirname(pack.path), name);
      write(path.join("content", rel), readFileSync(path.join(contentDir, rel)));
    }
  }

  const migDir = path.join(platformDir, "migrations", "versions");
  for (const entry of ["0001_init.py", "0002_next.py"]) {
    void entry;
  }
  const actualMigs = existsSync(migDir)
    ? (readDirPy(migDir))
    : [];
  for (const name of actualMigs) {
    write(path.join("migrations", "versions", name), "# mig\n");
  }

  // Native ASR/TTS runtime parity under _internal/
  write(path.join("_internal", "sherpa_onnx", "lib", "onnxruntime.dll"), "dll");
  write(path.join("_internal", "sherpa_onnx", "lib", "sherpa-onnx-c-api.dll"), "dll");
  write(path.join("_internal", "sherpa_onnx", "lib", "sherpa-onnx-cxx-api.dll"), "dll");
  write(path.join("_internal", "sherpa_onnx", "lib", "_sherpa_onnx.cp312-win_amd64.pyd"), "pyd");
  write(path.join("_internal", "av", "_core.cp312-win_amd64.pyd"), "pyd");
  write(path.join("_internal", "av.libs", "avcodec-61.dll"), "dll");
  write(path.join("_internal", "av.libs", "avformat-61.dll"), "dll");
  write(path.join("_internal", "av.libs", "avutil-59.dll"), "dll");
  write(path.join("_internal", "pywin32_system32", "pythoncom312.dll"), "dll");
  write(path.join("_internal", "pywin32_system32", "pywintypes312.dll"), "dll");
  write(path.join("_internal", "win32", "win32api.pyd"), "pyd");
  write(path.join("_internal", "win32", "win32crypt.pyd"), "pyd");
  write(path.join("_internal", "cryptography", "hazmat", "bindings", "_rust.abi3.pyd"), "pyd");
}

import { readdirSync } from "node:fs";
function readDirPy(dir) {
  return readdirSync(dir).filter((name) => name.endsWith(".py") && name !== "__init__.py").sort();
}

test("checkBackendFreshness：完整产物含语音和 ChatGPT 登录组件，缺失任一原生依赖即报错", (t) => {
  const nextDir = path.join(desktopRoot, ".next");
  mkdirSync(nextDir, { recursive: true });
  const tempRoot = mkdtempSync(path.join(nextDir, "freshness-test-"));
  t.after(() => {
    rmSync(tempRoot, { recursive: true, force: true });
  });

  const completeDir = path.join(tempRoot, "complete");
  populateCompleteDist(completeDir);
  const okRes = checkBackendFreshness(completeDir);
  assert.equal(okRes.ok, true, `unexpected issues: ${okRes.issues.join("; ")}`);
  assert.deepEqual(okRes.issues, []);

  const rules = path.join(completeDir, "contracts", "engagement.json");
  const current = readFileSync(rules);
  rmSync(rules);
  assert.ok(checkBackendFreshness(completeDir).issues.some(issue => issue.includes("engagement.json")));
  writeFileSync(rules, "{}");
  assert.ok(checkBackendFreshness(completeDir).issues.some(issue => issue.includes("engagement.json")));
  writeFileSync(rules, current);

  // The catalog and manifest can still exist when a single new rubric is absent or stale.
  const pack = path.join(completeDir, "content", "i07");
  const manifest = JSON.parse(readFileSync(path.join(pack, "release.i07.json"), "utf8"));
  const rubric = path.join(pack, manifest.parts.rubric);
  rmSync(rubric);
  assert.ok(checkBackendFreshness(completeDir).issues.some((issue) => issue.includes(rubric)));
  writeFileSync(rubric, "{}");
  assert.ok(checkBackendFreshness(completeDir).issues.some((issue) =>
    issue.includes(manifest.parts.rubric) && issue.includes("differs")));

  // Missing native DLL/.pyd must fail freshness parity
  for (const missingRel of [
    path.join("_internal", "sherpa_onnx", "lib", "_sherpa_onnx.cp312-win_amd64.pyd"),
    path.join("_internal", "av.libs", "avcodec-61.dll"),
    path.join("_internal", "pywin32_system32", "pythoncom312.dll"),
    path.join("_internal", "win32", "win32api.pyd"),
    path.join("_internal", "win32", "win32crypt.pyd"),
    path.join("_internal", "cryptography", "hazmat", "bindings", "_rust.abi3.pyd"),
  ]) {
    const partialDir = path.join(tempRoot, `missing-${path.basename(missingRel)}`);
    populateCompleteDist(partialDir);
    rmSync(path.join(partialDir, missingRel));
    // 同名前缀的其他扩展不能冒充实际导入的 Python 模块。
    if (missingRel.endsWith(".pyd")) {
      const similar = path.basename(missingRel).split(".")[0] + "_other.pyd";
      writeFileSync(path.join(partialDir, path.dirname(missingRel), similar), "pyd");
    }
    const failRes = checkBackendFreshness(partialDir);
    assert.equal(failRes.ok, false, `${missingRel} 缺失必须被检出`);
    const moduleName = path.basename(missingRel).split(/[.-]/)[0];
    assert.ok(failRes.issues.some((issue) => issue.startsWith("stale:") && issue.includes(moduleName)));
  }

  // Older career-sim.exe than prepare_offline_deps.py must fail freshness
  const staleDir = path.join(tempRoot, "stale-exe");
  populateCompleteDist(staleDir);
  const oldDate = new Date("2020-01-01T00:00:00Z");
  utimesSync(path.join(staleDir, "career-sim.exe"), oldDate, oldDate);
  const staleRes = checkBackendFreshness(staleDir);
  assert.equal(staleRes.ok, false);
  assert.ok(staleRes.issues.some((issue) => issue.includes("is newer than")));
});
