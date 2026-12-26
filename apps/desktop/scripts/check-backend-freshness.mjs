#!/usr/bin/env node
/**
 * Pre-build freshness gate for the frozen Python backend (`services/platform/packaging/dist/career-sim/`).
 *
 * Ensures Tauri builds never bundle an outdated or incomplete `career-sim.exe`,
 * `content/` (18 published scenario packs), `contracts/`, `migrations/`, or `postgres/`.
 *
 * Usage:
 *   node scripts/check-backend-freshness.mjs [--dist <dir>] [--rebuild]
 *   CAREER_SIM_AUTO_REBUILD_BACKEND=1 node scripts/check-backend-freshness.mjs
 */

import { spawnSync } from "node:child_process";
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url));
const DESKTOP_DIR = path.resolve(SCRIPT_DIR, "..");
const REPO_ROOT = path.resolve(DESKTOP_DIR, "..", "..");
const PLATFORM_DIR = path.join(REPO_ROOT, "services", "platform");
const CONTENT_DIR = path.join(REPO_ROOT, "content");
const CONTRACTS_DIR = path.join(REPO_ROOT, "contracts");
const DEFAULT_DIST_DIR = path.join(PLATFORM_DIR, "packaging", "dist", "career-sim");

function parseArgs(argv) {
  let distDir = DEFAULT_DIST_DIR;
  let rebuild = process.env.CAREER_SIM_AUTO_REBUILD_BACKEND === "1";
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--rebuild") {
      rebuild = true;
    } else if (arg === "--dist") {
      distDir = path.resolve(argv[++i]);
    } else if (arg.startsWith("--dist=")) {
      distDir = path.resolve(arg.slice("--dist=".length));
    }
  }
  return { distDir, rebuild };
}

function newestMtimeMs(targetPath, newest = { mtimeMs: 0, file: "" }) {
  if (!existsSync(targetPath)) return newest;
  const st = statSync(targetPath);
  if (st.isFile()) {
    const name = path.basename(targetPath);
    if (name.endsWith(".pyc") || name.endsWith(".pyo")) return newest;
    if (st.mtimeMs > newest.mtimeMs) {
      return { mtimeMs: st.mtimeMs, file: targetPath };
    }
    return newest;
  }
  if (st.isDirectory()) {
    const base = path.basename(targetPath);
    if (base === "__pycache__" || base.endsWith(".egg-info")) return newest;
    for (const entry of readdirSync(targetPath, { withFileTypes: true })) {
      newest = newestMtimeMs(path.join(targetPath, entry.name), newest);
    }
  }
  return newest;
}

function listMigrationFiles(dir) {
  if (!existsSync(dir)) return [];
  return readdirSync(dir)
    .filter((name) => name.endsWith(".py") && name !== "__init__.py")
    .sort();
}

function hasMatchingFile(dir, prefix, suffix) {
  if (!existsSync(dir) || !statSync(dir).isDirectory()) return false;
  return readdirSync(dir, { withFileTypes: true }).some(
    (entry) => entry.isFile() && entry.name.endsWith(suffix)
      && (suffix === ".pyd" ? entry.name.split(".", 1)[0] === prefix : entry.name.startsWith(prefix)),
  );
}

export function checkBackendFreshness(distDir = DEFAULT_DIST_DIR) {
  const issues = [];
  const exePath = path.join(distDir, "career-sim.exe");
  if (!existsSync(exePath)) {
    issues.push(`stale: missing frozen backend executable (${exePath})`);
  }
  for (const rel of [
    "alembic.ini",
    path.join("contracts", "enums.json"),
    path.join("content", "catalog.json"),
    path.join("postgres", "bin", "initdb.exe"),
  ]) {
    const full = path.join(distDir, rel);
    if (!existsSync(full)) {
      issues.push(`stale: missing bundled artifact (${full})`);
    }
  }

  const srcCatalogPath = path.join(CONTENT_DIR, "catalog.json");
  const distCatalogPath = path.join(distDir, "content", "catalog.json");
  let packDirs = [];
  if (existsSync(srcCatalogPath)) {
    const srcCatalog = JSON.parse(readFileSync(srcCatalogPath, "utf-8"));
    const packs = Array.isArray(srcCatalog.packs) ? srcCatalog.packs : [];
    if (packs.length !== 18) {
      issues.push(`stale: expected 18 published packs in content/catalog.json, found ${packs.length}`);
    }
    packDirs = [...new Set(packs.map((p) => String(p.path).split("/")[0]))].sort();
    for (const pack of packs) {
      const distPack = path.join(distDir, "content", ...String(pack.path).split("/"));
      if (!existsSync(distPack)) {
        issues.push(`stale: missing bundled scenario pack (${distPack})`);
      }
    }
    if (existsSync(distCatalogPath)) {
      const srcRaw = readFileSync(srcCatalogPath, "utf-8").trim();
      const distRaw = readFileSync(distCatalogPath, "utf-8").trim();
      if (srcRaw !== distRaw) {
        issues.push(`stale: dist/content/catalog.json differs from content/catalog.json`);
      }
    }
  }

  const srcMigs = listMigrationFiles(path.join(PLATFORM_DIR, "migrations", "versions"));
  const distMigs = listMigrationFiles(path.join(distDir, "migrations", "versions"));
  if (JSON.stringify(srcMigs) !== JSON.stringify(distMigs)) {
    issues.push(`stale: migrations parity mismatch (src=[${srcMigs.join(", ")}], dist=[${distMigs.join(", ")}])`);
  }

  const internalDir = path.join(distDir, "_internal");
  if (!existsSync(internalDir)) {
    issues.push(`stale: missing PyInstaller runtime directory (${internalDir})`);
  } else {
    for (const rel of [
      path.join("sherpa_onnx", "lib", "onnxruntime.dll"),
      path.join("sherpa_onnx", "lib", "sherpa-onnx-c-api.dll"),
      path.join("sherpa_onnx", "lib", "sherpa-onnx-cxx-api.dll"),
    ]) {
      const full = path.join(internalDir, rel);
      if (!existsSync(full)) {
        issues.push(`stale: missing bundled native ASR runtime (${full})`);
      }
    }
    const nativePatterns = [
      { dir: path.join(internalDir, "sherpa_onnx", "lib"), prefix: "_sherpa_onnx", suffix: ".pyd", desc: "sherpa_onnx native extension" },
      { dir: path.join(internalDir, "av"), prefix: "_core", suffix: ".pyd", desc: "PyAV _core native extension" },
      { dir: path.join(internalDir, "av.libs"), prefix: "avcodec-", suffix: ".dll", desc: "FFmpeg avcodec DLL" },
      { dir: path.join(internalDir, "av.libs"), prefix: "avformat-", suffix: ".dll", desc: "FFmpeg avformat DLL" },
      { dir: path.join(internalDir, "av.libs"), prefix: "avutil-", suffix: ".dll", desc: "FFmpeg avutil DLL" },
      { dir: path.join(internalDir, "pywin32_system32"), prefix: "pythoncom", suffix: ".dll", desc: "pywin32 pythoncom DLL" },
      { dir: path.join(internalDir, "pywin32_system32"), prefix: "pywintypes", suffix: ".dll", desc: "pywin32 pywintypes DLL" },
      { dir: path.join(internalDir, "win32"), prefix: "win32api", suffix: ".pyd", desc: "pywin32 win32api extension" },
      { dir: path.join(internalDir, "win32"), prefix: "win32crypt", suffix: ".pyd", desc: "ChatGPT DPAPI win32crypt extension" },
      { dir: path.join(internalDir, "cryptography", "hazmat", "bindings"), prefix: "_rust", suffix: ".pyd", desc: "ChatGPT cryptography _rust extension" },
    ];
    for (const { dir, prefix, suffix, desc } of nativePatterns) {
      if (!hasMatchingFile(dir, prefix, suffix)) {
        issues.push(`stale: missing bundled ${desc} (${path.join(dir, `${prefix}*${suffix}`)})`);
      }
    }
  }

  if (existsSync(exePath)) {
    const exeMtimeMs = statSync(exePath).mtimeMs;
    const watchTargets = [
      path.join(PLATFORM_DIR, "src"),
      path.join(PLATFORM_DIR, "migrations"),
      path.join(PLATFORM_DIR, "alembic.ini"),
      path.join(PLATFORM_DIR, "pyproject.toml"),
      path.join(PLATFORM_DIR, "scripts", "prepare_offline_deps.py"),
      path.join(PLATFORM_DIR, "packaging", "build.py"),
      path.join(PLATFORM_DIR, "packaging", "career-sim.spec"),
      CONTRACTS_DIR,
      srcCatalogPath,
      ...packDirs.map((dir) => path.join(CONTENT_DIR, dir)),
    ];
    let newest = { mtimeMs: 0, file: "" };
    for (const target of watchTargets) {
      newest = newestMtimeMs(target, newest);
    }
    if (newest.mtimeMs > exeMtimeMs) {
      issues.push(
        `stale: ${path.relative(REPO_ROOT, newest.file)} is newer than ${path.relative(REPO_ROOT, exePath)}`,
      );
    }
  }

  return { ok: issues.length === 0, issues };
}

function main() {
  const { distDir, rebuild } = parseArgs(process.argv.slice(2));
  let result = checkBackendFreshness(distDir);
  if (!result.ok && rebuild) {
    console.log("[backend-freshness] Frozen backend is stale; rebuilding via packaging/build.py...");
    const py = process.env.PYTHON || "python";
    const buildProc = spawnSync(py, [path.join(PLATFORM_DIR, "packaging", "build.py")], {
      cwd: REPO_ROOT,
      stdio: "inherit",
    });
    if (buildProc.status !== 0) {
      process.exit(buildProc.status ?? 1);
    }
    result = checkBackendFreshness(distDir);
  }
  if (!result.ok) {
    for (const issue of result.issues) {
      console.error(`[backend-freshness] ${issue}`);
    }
    console.error(
      "[backend-freshness] Run `python services/platform/packaging/build.py` (or pass --rebuild / CAREER_SIM_AUTO_REBUILD_BACKEND=1) to refresh the frozen backend.",
    );
    process.exit(1);
  }
  console.log(`[backend-freshness] OK: ${path.relative(REPO_ROOT, distDir)} is fresh and complete.`);
}

const isEntry = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isEntry) {
  main();
}
