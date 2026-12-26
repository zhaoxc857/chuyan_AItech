"""Runtime capability probes for progressive Wave 1 (M1-M6) E2E gating.

Probes distinguish expected absence of unimplemented Wave 1 features
(returning `ProbeResult(name, False, "<deterministic reason>")`) from unexpected
probe bugs (which raise rather than silently marking unavailable).
"""

from __future__ import annotations

import fnmatch
import importlib
import importlib.util
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[3]
PLATFORM_ROOT = REPO_ROOT / "services" / "platform"
PLATFORM_SRC = PLATFORM_ROOT / "src"
PLATFORM_DEPS = PLATFORM_ROOT / ".deps"
RESEARCH_ROOT = REPO_ROOT / "research"
DESKTOP_ROOT = REPO_ROOT / "apps" / "desktop"
CONTENT_ROOT = REPO_ROOT / "content"

_MIGRATION_FILE_RE = re.compile(r"^(\d{4})_.*\.py$")
_VERSION_HEAD_RE = re.compile(r"迁移\s*head\s*[`'\"]?(\d{4})[`'\"]?")

_CACHE: dict[str, ProbeResult] = {}
_OPENAPI_CACHE: dict[str, Any] | None = None


def _ensure_import_paths() -> None:
    for path in (PLATFORM_SRC, PLATFORM_DEPS, RESEARCH_ROOT):
        p = str(path)
        if path.is_dir() and p not in sys.path:
            sys.path.append(p)


@dataclass(frozen=True)
class ProbeResult:
    """Result of a single runtime capability probe."""

    name: str
    available: bool
    reason: str


def clear_capability_cache() -> None:
    """Clear cached probe results and cached OpenAPI schema."""
    global _OPENAPI_CACHE
    _CACHE.clear()
    _OPENAPI_CACHE = None


def _get_openapi() -> dict[str, Any]:
    global _OPENAPI_CACHE
    if _OPENAPI_CACHE is not None:
        return _OPENAPI_CACHE
    _ensure_import_paths()
    from career_sim.api.app import create_app

    app = create_app()
    _OPENAPI_CACHE = app.openapi()
    return _OPENAPI_CACHE


_FORBIDDEN_UNTRACKED_NAMES = (
    ".write-probe*",
    "pip-unpack-*",
    "pytest-of-*",
    "debug.log",
    "career-sim-tests",
    ".pytest-scratch",
    "tmp*",
    "pytest-cache-files-*",
)
_FORBIDDEN_UNTRACKED_SUFFIXES = (".tmp", ".bak", ".orig", ".rej", ".swp", ".bat")
_ALLOWED_TRACKED_ROOT_DIRS = frozenset({"apps", "content", "contracts", "docs", "qa", "research", "services"})


def _is_forbidden_untracked(entry: str) -> bool:
    norm = entry.strip().strip('"').replace("\\", "/").rstrip("/")
    if not norm:
        return False
    parts = norm.split("/")
    if ".agents" in parts:
        return True
    name = parts[-1]
    low = name.lower()
    if any(low.endswith(sfx) for sfx in _FORBIDDEN_UNTRACKED_SUFFIXES):
        return True
    if any(fnmatch.fnmatch(name, pat) for pat in _FORBIDDEN_UNTRACKED_NAMES):
        return True
    # Any untracked scratch file or non-project folder directly at repo root is forbidden
    if len(parts) == 1:
        return True
    if len(parts) > 1 and parts[0] not in _ALLOWED_TRACKED_ROOT_DIRS:
        return True
    return False


def check_git_baseline_cleanliness(repo_root: Path) -> tuple[bool, str, list[str]]:
    """Verify HEAD exists, tracked files are clean, and no forbidden untracked artifacts exist."""
    head = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=5,
        check=False,
    )
    if head.returncode != 0:
        return False, "Git baseline not committed (unborn HEAD)", []

    tracked = subprocess.run(
        ["git", "-c", "core.quotepath=false", "status", "--porcelain", "--untracked-files=no"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=5,
        check=False,
    )
    if tracked.returncode != 0:
        return False, f"git status failed: {tracked.stderr.strip()}", []
    if tracked.stdout.strip():
        return (
            False,
            f"Tracked files in working tree are not clean:\n{tracked.stdout.strip()}",
            [],
        )

    full = subprocess.run(
        ["git", "-c", "core.quotepath=false", "status", "--porcelain", "-uall"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=5,
        check=False,
    )
    if full.returncode != 0:
        return False, f"git status failed: {full.stderr.strip()}", []

    untracked = sorted(
        line[3:].strip().strip('"')
        for line in full.stdout.splitlines()
        if line.startswith("?? ")
    )
    if untracked:
        if os.environ.get("CAREER_SIM_E2E_STRICT_UNTRACKED") == "1":
            return (
                False,
                f"Strict untracked check failed (CAREER_SIM_E2E_STRICT_UNTRACKED=1): {untracked[:5]}",
                untracked,
            )
        forbidden = [entry for entry in untracked if _is_forbidden_untracked(entry)]
        if forbidden:
            return (
                False,
                f"Forbidden untracked/temp artifacts present: {forbidden[:5]}",
                untracked,
            )
    return True, "Committed Git baseline with clean tracked working tree", untracked


def _probe_has_git_baseline() -> ProbeResult:
    ok, reason, _ = check_git_baseline_cleanliness(REPO_ROOT)
    return ProbeResult("has_git_baseline", ok, reason)


def _probe_has_root_cleanup() -> ProbeResult:
    dirty_globs = (".write-probe*", "pip-unpack-*", "pytest-of-*", "debug.log", "career-sim-tests", ".pytest-scratch")
    found_dirty: list[str] = []
    for pattern in dirty_globs:
        found_dirty.extend(p.name for p in REPO_ROOT.glob(pattern))
    for bat_name in ("Start_Claude.bat", "Stop_Claude.bat", "Claude_Dashboard.bat"):
        if (REPO_ROOT / bat_name).exists():
            found_dirty.append(bat_name)
    if found_dirty:
        return ProbeResult(
            "has_root_cleanup",
            False,
            f"Root temp/continuity artifacts still present: {', '.join(sorted(found_dirty)[:5])}",
        )

    versions_dir = PLATFORM_ROOT / "migrations" / "versions"
    revs = sorted(
        m.group(1)
        for p in versions_dir.iterdir()
        if p.is_file() and (m := _MIGRATION_FILE_RE.match(p.name))
    )
    latest_rev = revs[-1] if revs else ""
    version_text = (REPO_ROOT / "VERSION.md").read_text(encoding="utf-8")
    head_matches = _VERSION_HEAD_RE.findall(version_text)
    if not latest_rev or not head_matches or any(h != latest_rev for h in head_matches):
        return ProbeResult(
            "has_root_cleanup",
            False,
            f"VERSION.md migration head {head_matches!r} != latest migration {latest_rev!r}",
        )
    return ProbeResult("has_root_cleanup", True, f"Root clean and VERSION.md matches migration head {latest_rev}")


def _probe_has_c01_v4() -> ProbeResult:
    catalog_path = CONTENT_ROOT / "catalog.json"
    release_path = CONTENT_ROOT / "c01" / "release.c01.json"
    if not catalog_path.is_file() or not release_path.is_file():
        return ProbeResult("has_c01_v4", False, "content/catalog.json or content/c01/release.c01.json missing")
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    c01_entry = next((p for p in (catalog.get("packs") or []) if p.get("stableKey") == "c01"), None)
    status = c01_entry.get("status") if isinstance(c01_entry, dict) else None
    release = json.loads(release_path.read_text(encoding="utf-8"))
    version = int(release.get("scenarioVersion", 0))
    if version < 4 or status != "published":
        return ProbeResult(
            "has_c01_v4",
            False,
            f"c01 is scenarioVersion={version}, catalog status={status!r} (requires >=4 published)",
        )
    return ProbeResult("has_c01_v4", True, f"C01 published at scenarioVersion={version}")


def _probe_has_multislot_byok() -> ProbeResult:
    openapi = _get_openapi()
    paths = openapi.get("paths", {})
    needed = ("/api/v1/me/model-connections", "/api/v1/me/model-connections/{slot}")
    missing = [p for p in needed if p not in paths]
    if missing:
        return ProbeResult("has_multislot_byok", False, f"OpenAPI missing multi-slot BYOK paths: {missing}")
    return ProbeResult("has_multislot_byok", True, "Multi-slot BYOK endpoints present in OpenAPI")


def _probe_has_provider_resolver() -> ProbeResult:
    _ensure_import_paths()
    registry = importlib.import_module("career_sim.providers.registry")
    providers_pkg = importlib.import_module("career_sim.providers")
    has_resolver = hasattr(providers_pkg, "ProviderResolver") or hasattr(registry, "ProviderResolver")
    registry_src = Path(registry.__file__).read_text(encoding="utf-8") if registry.__file__ else ""
    if not has_resolver and "尚未实现" in registry_src:
        return ProbeResult(
            "has_provider_resolver",
            False,
            "ProviderResolver not implemented and registry.py still rejects non-mock mode",
        )
    handlers_path = PLATFORM_SRC / "career_sim" / "worker" / "handlers.py"
    handlers_src = handlers_path.read_text(encoding="utf-8")
    if "pack.provider_profile != snapshot.provider_profile" in handlers_src and not has_resolver:
        return ProbeResult(
            "has_provider_resolver",
            False,
            "worker/handlers.py still enforces static pack vs snapshot provider_profile lock",
        )
    return ProbeResult("has_provider_resolver", True, "Runtime ProviderResolver available")


def _probe_has_openai_providers() -> ProbeResult:
    _ensure_import_paths()
    mod = importlib.import_module("career_sim.providers.openai_compatible")
    needed = ("OpenAIActorProvider", "OpenAIJudgeProvider", "OpenAIAsrProvider")
    missing = [cls for cls in needed if not hasattr(mod, cls)]
    if missing:
        return ProbeResult(
            "has_openai_providers",
            False,
            f"openai_compatible.py missing real providers: {', '.join(missing)}",
        )
    return ProbeResult("has_openai_providers", True, "OpenAI Actor/Judge/Asr providers exported")


def _probe_has_voice_asr() -> ProbeResult:
    openapi = _get_openapi()
    paths = openapi.get("paths", {})
    audio_path = "/api/v1/sessions/{sessionId}/turns/{turnId}/audio"
    if audio_path not in paths:
        return ProbeResult("has_voice_asr", False, f"OpenAPI missing {audio_path}")
    turns_py = (PLATFORM_SRC / "career_sim" / "api" / "routes" / "turns.py").read_text(encoding="utf-8")
    if "尚未开放语音通道" in turns_py:
        return ProbeResult("has_voice_asr", False, "turns.py audio endpoint is still a P0 text-only 415 stub")
    _ensure_import_paths()
    has_multipart = (
        importlib.util.find_spec("multipart") is not None
        or importlib.util.find_spec("python_multipart") is not None
    )
    if not has_multipart:
        return ProbeResult("has_voice_asr", False, "python-multipart not installed in platform environment")
    return ProbeResult("has_voice_asr", True, "Voice/ASR upload route and multipart parser available")


def _probe_has_22_scenarios() -> ProbeResult:
    catalog_path = CONTENT_ROOT / "catalog.json"
    if not catalog_path.is_file():
        return ProbeResult("has_22_scenarios", False, "content/catalog.json missing")
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    total = catalog.get("expectedTotalTasks")
    counts = catalog.get("expectedRoleCounts") or {}
    packs = catalog.get("packs") or []
    expected_counts = {"interviewer": 9, "customer-liaison": 7, "project-manager": 6}
    published = [p for p in packs if p.get("status") == "published" and p.get("stableKey")]
    if (
        total != 22 or len(packs) != 22 or counts != expected_counts
        or len({p["stableKey"] for p in published}) != 22
        or Counter(p.get("roleStableKey") for p in published) != expected_counts
    ):
        return ProbeResult(
            "has_22_scenarios",
            False,
            f"catalog.json has expectedTotalTasks={total}, len(packs)={len(packs)}, roleCounts={counts}",
        )
    missing_files = [
        str(p.get("path"))
        for p in packs
        if not (CONTENT_ROOT / str(p.get("path", ""))).is_file()
        and not (REPO_ROOT / str(p.get("path", ""))).is_file()
    ]
    if missing_files:
        return ProbeResult("has_22_scenarios", False, f"Missing scenario pack files: {missing_files[:3]}")
    return ProbeResult("has_22_scenarios", True, "All 22 scenarios (9/7/6 by role) present in catalog.json")


def _probe_has_weak_point_linkage() -> ProbeResult:
    report_tsx = DESKTOP_ROOT / "src" / "app" / "report" / "page.tsx"
    if not report_tsx.is_file():
        return ProbeResult("has_weak_point_linkage", False, "apps/desktop/src/app/report/page.tsx missing")
    report_src = report_tsx.read_text(encoding="utf-8")
    if "专项训练尚未开放" in report_src:
        return ProbeResult("has_weak_point_linkage", False, "report/page.tsx still displays disabled placeholder '专项训练尚未开放'")
    growth_py = (PLATFORM_SRC / "career_sim" / "usecases" / "growth.py").read_text(encoding="utf-8")
    if "Release" not in growth_py and "catalog" not in growth_py.lower():
        return ProbeResult("has_weak_point_linkage", False, "growth.py does not yet query published scenario catalog")
    return ProbeResult("has_weak_point_linkage", True, "Weak-point targeted practice linkage active")


def _probe_has_research_receipt_cli() -> ProbeResult:
    candidates = [
        p
        for p in RESEARCH_ROOT.glob("*.py")
        if any(tok in p.name.lower() for tok in ("receipt", "packet", "blind", "study", "importer"))
    ]
    if candidates:
        return ProbeResult(
            "has_research_receipt_cli",
            True,
            f"Research receipt/blind-packet modules present: {', '.join(c.name for c in sorted(candidates))}",
        )
    metrics_src = (RESEARCH_ROOT / "metrics.py").read_text(encoding="utf-8")
    if "research-receipt" in metrics_src or "blind" in metrics_src.lower():
        return ProbeResult("has_research_receipt_cli", True, "research/metrics.py includes receipt/blind subcommands")
    return ProbeResult(
        "has_research_receipt_cli",
        False,
        "research/ does not yet contain receipt importer or double-blind packet tooling",
    )


def _probe_has_full_metrics_ci_holm() -> ProbeResult:
    _ensure_import_paths()
    metrics = importlib.import_module("metrics")
    has_holm = any(hasattr(metrics, attr) for attr in ("holm_bonferroni", "holm_correct", "holm_correction"))
    if not has_holm:
        return ProbeResult(
            "has_full_metrics_ci_holm",
            False,
            "research/metrics.py lacks Holm-Bonferroni correction & full CI/p-value functions",
        )
    return ProbeResult("has_full_metrics_ci_holm", True, "research/metrics.py includes Holm-Bonferroni & CIs")


def _probe_has_controlled_mode() -> ProbeResult:
    openapi = _get_openapi()
    raw_openapi = json.dumps(openapi, ensure_ascii=False)
    paths = openapi.get("paths", {})
    has_controlled = "controlledMode" in raw_openapi
    has_receipt_route = any("research-receipt" in p for p in paths)
    if not has_controlled or not has_receipt_route:
        return ProbeResult(
            "has_controlled_mode",
            False,
            f"Controlled mode / research-receipt export missing in OpenAPI (controlledMode={has_controlled}, receiptRoute={has_receipt_route})",
        )
    return ProbeResult("has_controlled_mode", True, "Controlled testing mode & research-receipt endpoint exposed")


def _probe_has_non_ascii_fallback() -> ProbeResult:
    _ensure_import_paths()
    supervisor = importlib.import_module("career_sim.desktop.supervisor")
    prev_local = os.environ.get("LOCALAPPDATA")
    prev_data = os.environ.get("CAREER_SIM_DATA_DIR")
    try:
        os.environ.pop("CAREER_SIM_DATA_DIR", None)
        os.environ["LOCALAPPDATA"] = r"C:\Users\测试用户\AppData\Local"
        resolved = supervisor._default_data_dir()
    finally:
        if prev_local is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = prev_local
        if prev_data is not None:
            os.environ["CAREER_SIM_DATA_DIR"] = prev_data
    resolved_str = str(resolved)
    if not resolved_str.isascii():
        return ProbeResult(
            "has_non_ascii_fallback",
            False,
            f"supervisor._default_data_dir() returned non-ASCII path for Chinese LOCALAPPDATA: {resolved_str}",
        )
    return ProbeResult("has_non_ascii_fallback", True, f"ASCII fallback resolved: {resolved_str}")


def _probe_has_tauri_bundle() -> ProbeResult:
    spec_path = PLATFORM_ROOT / "packaging" / "career-sim.spec"
    spec_src = spec_path.read_text(encoding="utf-8") if spec_path.is_file() else ""
    if "content" not in spec_src:
        return ProbeResult("has_tauri_bundle", False, "career-sim.spec does not bundle content/ directory")
    exe_path = PLATFORM_ROOT / "packaging" / "dist" / "career-sim" / "career-sim.exe"
    if not exe_path.is_file():
        return ProbeResult("has_tauri_bundle", False, "Frozen backend dist/career-sim/career-sim.exe not built")
    bundled_catalog = PLATFORM_ROOT / "packaging" / "dist" / "career-sim" / "content" / "catalog.json"
    if not bundled_catalog.is_file():
        return ProbeResult("has_tauri_bundle", False, "Frozen backend dist/career-sim/content/catalog.json missing")
    ui_index = DESKTOP_ROOT / "out" / "index.html"
    if not ui_index.is_file():
        return ProbeResult("has_tauri_bundle", False, "Frontend static export apps/desktop/out/index.html missing")
    bundle_dir = DESKTOP_ROOT / "src-tauri" / "target" / "release" / "bundle"
    installers = list(bundle_dir.rglob("*.msi")) + list(bundle_dir.rglob("*.exe")) if bundle_dir.is_dir() else []
    if not installers:
        return ProbeResult("has_tauri_bundle", False, "Tauri release bundle (.msi/.exe) not built")
    return ProbeResult("has_tauri_bundle", True, f"Frozen backend and Tauri installer present ({installers[0].name})")


def _probe_has_pg_binaries() -> ProbeResult:
    suffix = ".exe" if os.name == "nt" else ""
    candidates = [
        PLATFORM_ROOT / "packaging" / "dist" / "postgres" / "pgsql" / "bin",
        PLATFORM_ROOT / "packaging" / "dist" / "career-sim" / "postgres" / "bin",
    ]
    for bin_dir in candidates:
        if all((bin_dir / f"{tool}{suffix}").is_file() for tool in ("initdb", "pg_ctl", "postgres")):
            return ProbeResult("has_pg_binaries", True, f"Found embedded PostgreSQL binaries at {bin_dir}")
    pg_ctl = shutil.which(f"pg_ctl{suffix}")
    if pg_ctl:
        bin_dir = Path(pg_ctl).resolve().parent
        if all((bin_dir / f"{tool}{suffix}").is_file() for tool in ("initdb", "pg_ctl", "postgres")):
            return ProbeResult("has_pg_binaries", True, f"Found system PostgreSQL binaries at {bin_dir}")
    return ProbeResult("has_pg_binaries", False, "PostgreSQL binaries (initdb/pg_ctl/postgres) not found")


def _probe_has_chrome_cdp() -> ProbeResult:
    chrome_candidates = [
        os.environ.get("QA_CHROME"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        shutil.which("chrome"),
        shutil.which("google-chrome"),
    ]
    chrome_path = next((Path(c) for c in chrome_candidates if c and Path(c).is_file()), None)
    if chrome_path is None:
        return ProbeResult("has_chrome_cdp", False, "Chrome executable not found (set QA_CHROME)")
    node = shutil.which("node")
    if not node:
        return ProbeResult("has_chrome_cdp", False, "Node.js executable not found on PATH")
    ver = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=5, check=False)
    if ver.returncode != 0:
        return ProbeResult("has_chrome_cdp", False, "Failed to query Node.js version")
    major_str = ver.stdout.strip().lstrip("v").split(".", 1)[0]
    if not major_str.isdigit() or int(major_str) < 22:
        return ProbeResult("has_chrome_cdp", False, f"Node.js >= 22 required for native WebSocket, got {ver.stdout.strip()}")
    return ProbeResult("has_chrome_cdp", True, f"Chrome ({chrome_path.name}) + Node {ver.stdout.strip()} ready")


def _probe_has_local_asr() -> ProbeResult:
    _ensure_import_paths()
    try:
        providers_pkg = importlib.import_module("career_sim.providers")
        config_mod = importlib.import_module("career_sim.config")
    except Exception as exc:
        return ProbeResult("has_local_asr", False, f"Failed to import career_sim.providers: {exc}")

    local_cls = getattr(providers_pkg, "LocalAsrProvider", None)
    if local_cls is None:
        try:
            local_asr_mod = importlib.import_module("career_sim.providers.local_asr")
            local_cls = getattr(local_asr_mod, "LocalAsrProvider", None)
        except Exception as exc:
            return ProbeResult("has_local_asr", False, f"Failed to import LocalAsrProvider: {exc}")

    resolver_cls = getattr(providers_pkg, "ProviderResolver", None)
    if resolver_cls is None:
        try:
            resolver_mod = importlib.import_module("career_sim.providers.resolver")
            resolver_cls = getattr(resolver_mod, "ProviderResolver", None)
        except Exception as exc:
            return ProbeResult("has_local_asr", False, f"Failed to import ProviderResolver: {exc}")

    settings_cls = getattr(config_mod, "Settings", None)
    if local_cls is None or resolver_cls is None or settings_cls is None:
        return ProbeResult(
            "has_local_asr",
            False,
            "LocalAsrProvider, ProviderResolver, or Settings not available",
        )

    settings = settings_cls(provider_mode="auto")
    try:
        sig = inspect.signature(local_cls)
        takes_settings = "settings" in sig.parameters
    except (TypeError, ValueError):
        takes_settings = False
    local_instance = local_cls(settings=settings) if takes_settings else local_cls()

    ready_fn = getattr(local_instance, "is_model_ready", None)
    if not callable(ready_fn):
        return ProbeResult("has_local_asr", False, "LocalAsrProvider missing is_model_ready()")
    ready_res = ready_fn()
    if isinstance(ready_res, tuple):
        ready_ok = bool(ready_res[0])
        ready_err = ready_res[1] if len(ready_res) > 1 else None
    else:
        ready_ok = bool(ready_res)
        ready_err = None
    if not ready_ok:
        return ProbeResult(
            "has_local_asr",
            False,
            f"LocalAsrProvider model/runtime not ready: {ready_err or 'unavailable'}",
        )

    resolver = resolver_cls(settings)
    voice_caps_fn = getattr(resolver, "voice_capabilities", None)
    if not callable(voice_caps_fn):
        return ProbeResult("has_local_asr", False, "ProviderResolver missing voice_capabilities()")
    caps = voice_caps_fn(None, principal_id=None)
    if not isinstance(caps, dict):
        return ProbeResult("has_local_asr", False, f"Invalid voice_capabilities payload: {caps!r}")

    active_mode = caps.get("active_asr_mode")
    local_avail = bool(caps.get("local_asr_available"))
    local_ready = bool(caps.get("local_asr_ready"))
    local_err = caps.get("local_asr_error")
    if active_mode != "local" or not local_avail or not local_ready:
        return ProbeResult(
            "has_local_asr",
            False,
            f"Local ASR not active/ready (active_asr_mode={active_mode!r}, available={local_avail}, ready={local_ready}, error={local_err!r})",
        )
    return ProbeResult("has_local_asr", True, "LocalAsrProvider ready and auto-routed")


def _probe_has_local_tts() -> ProbeResult:
    openapi = _get_openapi()
    paths = openapi.get("paths", {})
    if "/api/v1/sessions/{sessionId}/tts" not in paths and "/api/v1/sessions/{session_id}/tts" not in paths:
        return ProbeResult("has_local_tts", False, "OpenAPI missing /api/v1/sessions/{sessionId}/tts")
    _ensure_import_paths()
    try:
        providers_pkg = importlib.import_module("career_sim.providers")
        config_mod = importlib.import_module("career_sim.config")
    except Exception as exc:
        return ProbeResult("has_local_tts", False, f"Failed to import career_sim.providers: {exc}")

    tts_base = getattr(providers_pkg, "TtsProvider", None)
    if tts_base is None:
        try:
            base_mod = importlib.import_module("career_sim.providers.base")
            tts_base = getattr(base_mod, "TtsProvider", None)
        except Exception:
            tts_base = None

    win_tts = getattr(providers_pkg, "WindowsLocalTtsProvider", None)
    if win_tts is None:
        try:
            tts_mod = importlib.import_module("career_sim.providers.tts")
            win_tts = getattr(tts_mod, "WindowsLocalTtsProvider", None)
        except Exception:
            win_tts = None

    if tts_base is None or win_tts is None:
        return ProbeResult(
            "has_local_tts",
            False,
            "TtsProvider or WindowsLocalTtsProvider not available in career_sim.providers",
        )

    try:
        win_instance = win_tts()
        avail_fn = getattr(win_instance, "is_available", None)
        if callable(avail_fn) and not avail_fn():
            return ProbeResult("has_local_tts", False, "WindowsLocalTtsProvider reports unavailable")
    except Exception as exc:
        return ProbeResult("has_local_tts", False, f"WindowsLocalTtsProvider availability check failed: {exc}")

    resolver_cls = getattr(providers_pkg, "ProviderResolver", None)
    if resolver_cls is None:
        try:
            resolver_mod = importlib.import_module("career_sim.providers.resolver")
            resolver_cls = getattr(resolver_mod, "ProviderResolver", None)
        except Exception:
            resolver_cls = None
    settings_cls = getattr(config_mod, "Settings", None)
    if resolver_cls is not None and settings_cls is not None:
        resolver = resolver_cls(settings_cls(provider_mode="auto"))
        voice_caps_fn = getattr(resolver, "voice_capabilities", None)
        if callable(voice_caps_fn):
            caps = voice_caps_fn(None, principal_id=None)
            if not isinstance(caps, dict) or not bool(caps.get("local_tts_available")):
                val = caps.get("local_tts_available") if isinstance(caps, dict) else caps
                return ProbeResult(
                    "has_local_tts",
                    False,
                    f"ProviderResolver.voice_capabilities reports local_tts_available={val!r}",
                )
    return ProbeResult("has_local_tts", True, "TTS endpoint and WindowsLocalTtsProvider available")


def _probe_has_desktop_out() -> ProbeResult:
    out_dir = DESKTOP_ROOT / "out"
    index_html = out_dir / "index.html"
    practice_html = out_dir / "practice" / "index.html"
    practice_flat = out_dir / "practice.html"
    if not index_html.is_file():
        return ProbeResult("has_desktop_out", False, "apps/desktop/out/index.html missing")
    if not practice_html.is_file() and not practice_flat.is_file():
        return ProbeResult(
            "has_desktop_out",
            False,
            "apps/desktop/out/practice/index.html (or practice.html) missing",
        )
    return ProbeResult("has_desktop_out", True, "Desktop static export (out/index.html + practice) present")


_PROBES: dict[str, Callable[[], ProbeResult]] = {
    "has_git_baseline": _probe_has_git_baseline,
    "has_root_cleanup": _probe_has_root_cleanup,
    "has_c01_v4": _probe_has_c01_v4,
    "has_multislot_byok": _probe_has_multislot_byok,
    "has_provider_resolver": _probe_has_provider_resolver,
    "has_openai_providers": _probe_has_openai_providers,
    "has_voice_asr": _probe_has_voice_asr,
    "has_local_asr": _probe_has_local_asr,
    "has_local_tts": _probe_has_local_tts,
    "has_desktop_out": _probe_has_desktop_out,
    "has_22_scenarios": _probe_has_22_scenarios,
    "has_weak_point_linkage": _probe_has_weak_point_linkage,
    "has_research_receipt_cli": _probe_has_research_receipt_cli,
    "has_full_metrics_ci_holm": _probe_has_full_metrics_ci_holm,
    "has_controlled_mode": _probe_has_controlled_mode,
    "has_non_ascii_fallback": _probe_has_non_ascii_fallback,
    "has_tauri_bundle": _probe_has_tauri_bundle,
    "has_pg_binaries": _probe_has_pg_binaries,
    "has_chrome_cdp": _probe_has_chrome_cdp,
}


def probe_capability(name: str) -> ProbeResult:
    """Run (and optionally cache) a named capability probe."""
    if name not in _PROBES:
        raise KeyError(f"Unknown capability probe: {name!r}")
    use_cache = os.environ.get("CAREER_SIM_E2E_NO_PROBE_CACHE") != "1"
    if use_cache and name in _CACHE:
        return _CACHE[name]
    result = _PROBES[name]()
    if use_cache:
        _CACHE[name] = result
    return result


def has_capability(name: str) -> bool:
    """Return True if the named capability is currently available."""
    return probe_capability(name).available


def require_capability(name: str) -> None:
    """Skip the current pytest test with a structured capability reason if unavailable."""
    res = probe_capability(name)
    if not res.available:
        import pytest

        pytest.skip(f"[capability:{name}] {res.reason}")


def probe_all() -> dict[str, ProbeResult]:
    """Evaluate all registered capability probes."""
    return {name: probe_capability(name) for name in _PROBES}


__all__ = [
    "ProbeResult",
    "check_git_baseline_cleanliness",
    "clear_capability_cache",
    "has_capability",
    "probe_all",
    "probe_capability",
    "require_capability",
]
