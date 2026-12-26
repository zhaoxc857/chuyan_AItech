"""内容 seed 集成测试（真实 PostgreSQL）。

验收：从 contracts fixtures 载入 C01 发布包并落库；重复执行为幂等；
落库后可原样重建发布包（DB 与 fixture 走同一条只读视图）。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select

from career_sim.content.pack import PackError
from career_sim.content.seed import seed_release_pack
from career_sim.domain.models import (
    PromptVersion,
    Release,
    RoleVersion,
    RubricVersion,
    Scenario,
    ScenarioVersion,
)
from career_sim.usecases.release_content import release_pack_from_db

pytestmark = pytest.mark.postgres


def test_seed_is_idempotent(pg_session, pg_clean, pack, contracts):
    first = seed_release_pack(pg_session, pack, contracts)
    pg_session.commit()
    assert first.created, "首次 seed 应创建内容行"
    release_id = first.release_id
    assert release_id == uuid.UUID(pack.release_id)

    second = seed_release_pack(pg_session, pack, contracts)
    pg_session.commit()
    assert second.existing, "第二次 seed 应全部命中已存在行"
    assert not second.created
    assert second.release_id == release_id

    assert pg_session.scalar(select(func.count()).select_from(Release)) == 1
    assert pg_session.scalar(select(func.count()).select_from(ScenarioVersion)) == 1
    assert pg_session.scalar(select(func.count()).select_from(RubricVersion)) == 1
    assert pg_session.scalar(select(func.count()).select_from(PromptVersion)) == 1
    assert pg_session.scalar(select(func.count()).select_from(RoleVersion)) == 1
    assert pg_session.scalar(select(func.count()).select_from(Scenario)) == 1


def test_release_row_matches_pack(pg_session, pg_clean, pack, contracts):
    result = seed_release_pack(pg_session, pack, contracts)
    pg_session.commit()
    release = pg_session.get(Release, result.release_id)
    assert release.stable_key == pack.stable_key
    assert release.version == pack.scenario_version
    assert release.scenario_stable_key == pack.scenario_stable_key
    assert release.digest == pack.digest
    assert release.release_status == pack.release_status
    assert release.scorer_policy_version == pack.scorer_policy_version
    assert release.provider_profile["actor"]["modelId"] == pack.actor_config["modelId"]
    assert release.provider_profile["judge"]["modelId"] == pack.judge_config["modelId"]


def test_release_pack_round_trips_from_db(pg_session, pg_clean, pack, contracts):
    result = seed_release_pack(pg_session, pack, contracts)
    pg_session.commit()
    rebuilt = release_pack_from_db(pg_session, result.release_id)

    assert rebuilt.stable_key == pack.stable_key
    assert rebuilt.scenario_version == pack.scenario_version
    assert rebuilt.title == pack.title
    assert rebuilt.bound_criteria == pack.bound_criteria
    assert rebuilt.required_criteria == pack.required_criteria
    assert [p.code for p in rebuilt.phases] == [p.code for p in pack.phases]
    assert rebuilt.allowed_facts("deadline_probe") == pack.allowed_facts("deadline_probe")
    assert rebuilt.max_completed_turns == pack.max_completed_turns
    assert rebuilt.actor_config["modelId"] == pack.actor_config["modelId"]
    assert rebuilt.judge_config["modelId"] == pack.judge_config["modelId"]
    assert rebuilt.provider_status == pack.provider_status


def test_seed_rejects_conflicting_release_id(pg_session, pg_clean, pack, contracts):
    import copy

    seed_release_pack(pg_session, pack, contracts)
    pg_session.commit()

    conflicting = copy.deepcopy(pack.raw)
    conflicting["releaseId"] = str(uuid.uuid4())
    from career_sim.content.pack import ReleasePack

    with pytest.raises(PackError):
        seed_release_pack(pg_session, ReleasePack(raw=conflicting), contracts)
    pg_session.rollback()

    # --force 允许覆盖
    forced = seed_release_pack(
        pg_session, ReleasePack(raw=conflicting), contracts, force=True
    )
    pg_session.commit()
    assert forced.existing


def test_cli_seed_check_does_not_write(contracts):
    """``--check`` 只校验不写库（不需要数据库）。"""
    from career_sim.content.seed import main

    code = main(["--check", "--contracts", str(contracts.root)])
    assert code == 0


def test_cli_seed_rejects_non_pack_json(contracts):
    """把一个不是发布包的 JSON 传给 --pack：必须校验失败并返回 1。

    用 contracts/enums.json 当反例，避免在测试里造临时文件
（本仓库测试不依赖 tmp_path，便于在只读沙箱里跑）。
    """
    from career_sim.content.seed import main

    code = main(
        [
            "--check",
            "--pack",
            str(contracts.root / "enums.json"),
            "--contracts",
            str(contracts.root),
        ]
    )
    assert code == 1


def test_seed_rejects_digest_mismatch(pg_session, pack, contracts):
    """digest 不是占位值且与复算不一致时，校验必须阻断（不得静默放行）。"""
    import copy

    from career_sim.content.loader import validate_release_pack
    from career_sim.content.pack import ReleasePack

    broken = copy.deepcopy(pack.raw)
    broken["digest"] = "sha256:" + "0" * 64
    report = validate_release_pack(ReleasePack(raw=broken), contracts, use_jsonschema=False)
    assert not report.ok
    assert any("digest" in item for item in report.errors), report.errors


def test_seed_all_catalog_is_idempotent_in_postgres(pg_session, pg_clean, contracts):
    from career_sim.content.loader import load_and_validate_pack, load_catalog_pack_paths
    from career_sim.content_path import default_content_dir

    content_dir = default_content_dir()
    assert content_dir is not None
    paths = load_catalog_pack_paths(content_dir / "catalog.json")
    assert len(paths) == 22

    for pack_path in paths:
        pack, report = load_and_validate_pack(pack_path, contracts)
        assert report.ok, (pack_path, report.errors)
        res = seed_release_pack(pg_session, pack, contracts)
        assert res.created
    pg_session.commit()

    for pack_path in paths:
        pack, _ = load_and_validate_pack(pack_path, contracts)
        res = seed_release_pack(pg_session, pack, contracts)
        assert res.existing and not res.created
    pg_session.commit()

    assert pg_session.scalar(select(func.count()).select_from(Release)) == 22
    assert pg_session.scalar(select(func.count()).select_from(Scenario)) == 22
    assert pg_session.scalar(select(func.count()).select_from(RoleVersion)) == 22
    assert pg_session.scalar(select(func.count()).select_from(ScenarioVersion)) == 22
    assert pg_session.scalar(select(func.count()).select_from(RubricVersion)) == 22
    assert pg_session.scalar(select(func.count()).select_from(PromptVersion)) == 22
