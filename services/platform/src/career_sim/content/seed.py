"""内容 seed：从 contracts fixtures 载入发布包并落库。

用法::

    python -m career_sim.content.seed --default
    python -m career_sim.content.seed --pack path/to/release-pack.json
    python -m career_sim.content.seed --check --default      # 只校验不写库
    python -m career_sim.content.seed --default --force      # 允许覆盖同键不同 id 的行

幂等：同一 (stable_key, version) 重复执行不产生重复行（UNIQUE 约束 +
存在性检查）。发布包是内容仓库的唯一来源，不复制真实练习数据。
"""

from __future__ import annotations

import argparse
import sys
import uuid
from dataclasses import dataclass, field
from datetime import UTC
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from career_sim.content.loader import (
    Contracts,
    load_and_validate_pack,
    load_catalog_pack_paths,
    load_contracts,
)
from career_sim.content.pack import PackError, ReleasePack
from career_sim.content_path import default_content_dir, require_content_dir
from career_sim.domain.models import (
    PromptVersion,
    Release,
    ReleaseStatus,
    ReviewStatus,
    RoleVersion,
    RubricVersion,
    Scenario,
    ScenarioVersion,
)


@dataclass
class SeedResult:
    """seed 结果统计。"""

    created: list[str] = field(default_factory=list)
    existing: list[str] = field(default_factory=list)
    release_id: uuid.UUID | None = None
    stable_key: str = ""
    version: int = 0

    def summary(self) -> str:
        return (
            f"release {self.stable_key} v{self.version} (id={self.release_id}); "
            f"created={len(self.created)} existing={len(self.existing)}"
        )


def _parse_uuid(value: Any, label: str) -> uuid.UUID | None:
    if value is None:
        return None
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError) as exc:
        raise PackError(f"{label} 不是合法 UUID: {value!r}") from exc


def _get_or_create(
    session: Session,
    model: Any,
    *,
    lookup: dict[str, Any],
    create: dict[str, Any],
    label: str,
    force: bool,
    result: SeedResult,
) -> Any:
    existing = session.execute(select(model).filter_by(**lookup)).scalar_one_or_none()
    if existing is not None:
        result.existing.append(label)
        return existing
    row = model(**create)
    session.add(row)
    session.flush()
    result.created.append(label)
    return row


def seed_release_pack(
    session: Session,
    pack: ReleasePack,
    contracts: Contracts,
    *,
    force: bool = False,
) -> SeedResult:
    """把一个校验通过的发布包写入内容表（幂等）。"""
    result = SeedResult(stable_key=pack.stable_key, version=pack.scenario_version)

    _get_or_create(
        session,
        Scenario,
        lookup={"stable_key": pack.scenario_stable_key},
        create={
            "stable_key": pack.scenario_stable_key,
            "title": pack.title,
            "status": "active",
        },
        label=f"scenario:{pack.scenario_stable_key}",
        force=force,
        result=result,
    )

    role = pack.role
    _get_or_create(
        session,
        RoleVersion,
        lookup={"stable_key": str(role["stableKey"]), "version": int(role["version"])},
        create={
            "stable_key": str(role["stableKey"]),
            "version": int(role["version"]),
            "name": str(role["name"]),
            "identity": str(role["identity"]),
            "stance": str(role["stance"]),
            "knowledge_boundary": str(role["knowledgeBoundary"]),
            "emotion_tone": str(role["emotionTone"]),
            "probe_strategy": str(role["probeStrategy"]),
            "disclosable_fact_ids": list(role.get("disclosableFactIds", [])),
            "review_status": ReviewStatus.IN_REVIEW.value,
        },
        label=f"role:{role['stableKey']}@v{role['version']}",
        force=force,
        result=result,
    )
    role_version_id = session.execute(
        select(RoleVersion.id).filter_by(
            stable_key=str(role["stableKey"]), version=int(role["version"])
        )
    ).scalar_one()

    scenario = pack.scenario
    _get_or_create(
        session,
        ScenarioVersion,
        lookup={"stable_key": str(scenario["stableKey"]), "version": int(scenario["version"])},
        create={
            "stable_key": str(scenario["stableKey"]),
            "version": int(scenario["version"]),
            "title": str(scenario["title"]),
            "summary": str(scenario["summary"]),
            "goal": str(scenario["goal"]),
            "role_stable_key": str(scenario["roleStableKey"]),
            "role_version": int(scenario["roleVersion"]),
            "public_constraints": list(scenario.get("publicConstraints", [])),
            "modality_support": dict(scenario.get("modalitySupport", {})),
            "estimated_minutes": int(scenario.get("estimatedMinutes", 8)),
            "opening": dict(scenario.get("opening", {})),
            "phases": list(scenario.get("phases", [])),
            "disclosure_rules": list(scenario.get("disclosureRules", [])),
            "hidden_references": list(scenario.get("hiddenReferences", [])),
            "fallback_probes": list(scenario.get("fallbackProbes", [])),
            "end_rules": dict(scenario.get("endRules", {})),
            "expected_main_turns": int(scenario.get("expectedMainTurns", 5)),
            "criterion_candidates": list(scenario.get("criterionCandidates", [])),
            "review_status": str(scenario.get("reviewStatus", "draft")),
            "audit": dict(scenario.get("audit", {})),
        },
        label=f"scenario:{scenario['stableKey']}@v{scenario['version']}",
        force=force,
        result=result,
    )
    scenario_version_id = session.execute(
        select(ScenarioVersion.id).filter_by(
            stable_key=str(scenario["stableKey"]), version=int(scenario["version"])
        )
    ).scalar_one()

    rubric = pack.rubric
    _get_or_create(
        session,
        RubricVersion,
        lookup={"stable_key": str(rubric["stableKey"]), "version": int(rubric["version"])},
        create={
            "stable_key": str(rubric["stableKey"]),
            "version": int(rubric["version"]),
            "title": str(rubric["title"]),
            "applies_to_scenario_keys": list(rubric.get("appliesToScenarioStableKeys", [])),
            "level_scale": dict(rubric.get("levelScale", {})),
            "dimensions": list(rubric.get("dimensions", [])),
            "aggregation": dict(rubric.get("aggregation", {})),
            "language": str(rubric.get("language", "zh-CN")),
            "input_contract": str(rubric.get("inputContract", "text_only")),
            "review_status": str(rubric.get("reviewStatus", "draft")),
            "notes": rubric.get("notes"),
        },
        label=f"rubric:{rubric['stableKey']}@v{rubric['version']}",
        force=force,
        result=result,
    )
    rubric_version_id = session.execute(
        select(RubricVersion.id).filter_by(
            stable_key=str(rubric["stableKey"]), version=int(rubric["version"])
        )
    ).scalar_one()

    prompt = pack.prompt
    _get_or_create(
        session,
        PromptVersion,
        lookup={"stable_key": str(prompt["promptId"]), "version": str(prompt["version"])},
        create={
            "stable_key": str(prompt["promptId"]),
            "version": str(prompt["version"]),
            "language": str(prompt.get("language", "zh-CN")),
            "actor": dict(prompt.get("actor", {})),
            "judge": dict(prompt.get("judge", {})),
            "separation": dict(prompt.get("separation", {})),
        },
        label=f"prompt:{prompt['promptId']}@{prompt['version']}",
        force=force,
        result=result,
    )
    prompt_version_id = session.execute(
        select(PromptVersion.id).filter_by(
            stable_key=str(prompt["promptId"]), version=str(prompt["version"])
        )
    ).scalar_one()

    # ---- 发布清单 -----------------------------------------------------
    release_id = _parse_uuid(pack.release_id, "releaseId") or uuid.uuid4()
    existing_release = session.execute(
        select(Release).filter_by(stable_key=pack.stable_key, version=pack.scenario_version)
    ).scalar_one_or_none()
    if existing_release is not None:
        if existing_release.id != release_id and not force:
            raise PackError(
                f"已存在 release {pack.stable_key} v{pack.scenario_version}，"
                f"id 为 {existing_release.id}，与发布包 {release_id} 不一致；"
                "确认内容一致后用 --force 覆盖"
            )
        result.existing.append(f"release:{pack.stable_key}@v{pack.scenario_version}")
        result.release_id = existing_release.id
        return result

    release = Release(
        id=release_id,
        stable_key=pack.stable_key,
        version=pack.scenario_version,
        schema_version=pack.schema_version,
        scenario_stable_key=pack.scenario_stable_key,
        role_version_id=role_version_id,
        scenario_version_id=scenario_version_id,
        rubric_version_id=rubric_version_id,
        prompt_version_id=prompt_version_id,
        scorer_policy_version=pack.scorer_policy_version,
        scorer_policy=pack.scorer_policy,
        provider_profile=pack.provider_profile,
        digest=pack.digest,
        release_status=ReleaseStatus(pack.release_status).value,
        published_at=_parse_datetime(pack.published_at),
        review=dict(pack.raw.get("review", {})),
        notice=pack.notice,
    )
    session.add(release)
    session.flush()
    result.created.append(f"release:{pack.stable_key}@v{pack.scenario_version}")
    result.release_id = release.id
    return result


def _parse_datetime(value: str):
    from datetime import datetime

    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="career_sim.content.seed",
        description="从 content/catalog.json 或 contracts fixtures 载入发布包并落库（幂等，可重复执行）。",
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--pack",
        help="发布包 JSON 路径（支持内嵌 content 或分部 parts 清单）",
    )
    source.add_argument(
        "--default",
        action="store_true",
        help="自动探测 content/catalog.json 载入全部已发布任务包；未发现时回退到 contracts/fixtures/c01-release-pack.json",
    )
    source.add_argument(
        "--all",
        action="store_true",
        help="从 content/catalog.json 载入全部已发布任务包（未找到目录时报错退出）",
    )
    source.add_argument(
        "--catalog",
        nargs="?",
        const="__auto__",
        default=None,
        help="catalog.json 路径或所在目录；省略值时自动探测 content/catalog.json",
    )
    parser.add_argument("--check", action="store_true", help="只校验发布包，不写库")
    parser.add_argument("--force", action="store_true", help="允许覆盖同键不同 id 的既有行")
    parser.add_argument("--contracts", help="contracts/ 目录（默认自动探测或 PLATFORM_CONTRACTS_DIR）")
    parser.add_argument("--content", help="content/ 目录（默认自动探测或 PLATFORM_CONTENT_DIR）")
    parser.add_argument(
        "--database-url",
        help="覆盖 PLATFORM_DATABASE_URL（不写入库时可省略）",
    )
    return parser


def _resolve_explicit_catalog(catalog_arg: str | None, content_arg: str | None) -> Path:
    if catalog_arg is not None and catalog_arg != "__auto__":
        candidate = Path(catalog_arg).expanduser()
        if candidate.is_dir():
            candidate = candidate / "catalog.json"
        if not candidate.is_file():
            raise PackError(f"找不到 catalog.json: {candidate}")
        return candidate
    if content_arg:
        candidate = Path(content_arg).expanduser() / "catalog.json"
        if not candidate.is_file():
            raise PackError(f"在 --content 目录中找不到 catalog.json: {candidate}")
        return candidate
    return require_content_dir() / "catalog.json"


def _resolve_pack_paths(args: argparse.Namespace, contracts: Contracts) -> list[Path]:
    if args.pack:
        return [Path(args.pack).expanduser()]
    if args.all or args.catalog is not None:
        catalog_path = _resolve_explicit_catalog(args.catalog, args.content)
        return load_catalog_pack_paths(catalog_path)
    if args.content:
        candidate = Path(args.content).expanduser() / "catalog.json"
        if not candidate.is_file():
            raise PackError(f"在 --content 目录中找不到 catalog.json: {candidate}")
        return load_catalog_pack_paths(candidate)
    content_dir = default_content_dir()
    if content_dir is not None:
        return load_catalog_pack_paths(content_dir / "catalog.json")
    return [contracts.fixtures_dir / "c01-release-pack.json"]


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    from career_sim.config import Settings

    settings = Settings.from_env()
    if args.database_url:
        settings = Settings(**{**settings.__dict__, "database_url": args.database_url})

    contracts_root = Path(args.contracts).expanduser() if args.contracts else None
    try:
        contracts = load_contracts(contracts_root)
    except PackError as exc:
        print(f"[seed] 契约目录载入失败: {exc}", file=sys.stderr)
        return 2

    try:
        pack_paths = _resolve_pack_paths(args, contracts)
    except (PackError, RuntimeError) as exc:
        print(f"[seed] 发布目录解析失败: {exc}", file=sys.stderr)
        return 2

    validated: list[ReleasePack] = []
    used_jsonschema = False
    for pack_path in pack_paths:
        try:
            pack, report = load_and_validate_pack(pack_path, contracts)
        except PackError as exc:
            print(f"[seed] 发布包载入失败: {exc}", file=sys.stderr)
            return 2

        for warning in report.warnings:
            print(f"[seed] 警告: {warning}")
        if not report.ok:
            print(
                f"[seed] 发布包校验未通过（{pack_path}，{len(report.errors)} 项）:",
                file=sys.stderr,
            )
            for item in report.errors:
                print(f"  - {item}", file=sys.stderr)
            return 1
        print(f"[seed] 校验通过: {pack.stable_key} v{pack.scenario_version} ({pack.title})")
        print(
            f"[seed] 供应商: provider={pack.provider_profile.get('profileId')} "
            f"status={pack.provider_status} actor={pack.actor_config.get('modelId')} "
            f"judge={pack.judge_config.get('modelId')}"
        )
        print(f"[seed] 绑定指标: {', '.join(pack.bound_criteria)}")
        if report.used_jsonschema:
            used_jsonschema = True
        validated.append(pack)
    if used_jsonschema:
        print("[seed] 已用 jsonschema 交叉校验")

    if args.check:
        print(f"[seed] --check：共校验 {len(validated)} 个发布包，不写库")
        return 0

    from career_sim.db import make_engine, make_session_factory

    engine = make_engine(settings.database_url)
    factory = make_session_factory(engine)
    with factory() as session:
        results: list[SeedResult] = []
        try:
            for pack in validated:
                results.append(seed_release_pack(session, pack, contracts, force=args.force))
            session.commit()
        except PackError as exc:
            session.rollback()
            print(f"[seed] 落库失败: {exc}", file=sys.stderr)
            return 1
        except Exception as exc:  # noqa: BLE001
            session.rollback()
            print(f"[seed] 落库异常: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        for result in results:
            print(f"[seed] 落库完成: {result.summary()}")
            for label in result.created:
                print(f"  + {label}")
            for label in result.existing:
                print(f"  = {label}（已存在，跳过）")
    engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
