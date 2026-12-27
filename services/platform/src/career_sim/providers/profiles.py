"""供应商配置指纹；只绑定发布元数据，不读取系统凭据或触发调用。"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from career_sim.domain.cloud_claims import CLAIM_CHECK
from career_sim.providers.demo import DEMO_MODELS
from career_sim.providers.openai_compatible import (
    CLOUD_REVIEW_PROTOCOL,
    DEEPSEEK_JSON,
    deepseek_chat,
    local_qwen35,
)

REVIEW_PROTOCOL_CHANGED = "原云评审规则已无法复现，已停止评分并保留作答。请重新开始练习，按同一套新规则评审。"
# 仅用于读取和导出历史报告。旧协议不可沿用当前适配器继续派发。
_READABLE_REVIEW_PROTOCOLS = ("rev-v1", "rev-v2", "rev-v3", "rev-v4", CLOUD_REVIEW_PROTOCOL)


def uses_cloud_review(judge: dict[str, Any]) -> bool:
    """订阅和兼容接口共用云评审提示词。本机 Qwen 的规则由 localReviewFormat 冻结。"""
    return judge.get("provider") == "chatgpt-plan" or (
        judge.get("provider") == "openai-compatible"
        and not local_qwen35(str(judge.get("baseUrl", "")), str(judge.get("modelId", "")), allow_local=True)
    )


def review_protocol_supported(profile: dict[str, Any]) -> bool:
    """与历史回读分开判断。不能根据当前默认值猜测未标记的协议。"""
    judge = profile.get("judge") if isinstance(profile, dict) else None
    return not isinstance(judge, dict) or not uses_cloud_review(judge) or (
        judge.get("reviewProtocol") == CLOUD_REVIEW_PROTOCOL
        # 单项改写复评只传 judge，整场评审还须核对快照的比较标记。
        and ("profileId" not in profile or str(profile["profileId"]).endswith(f"-{CLOUD_REVIEW_PROTOCOL}"))
    )


def has_frozen_review_protocol(profile: dict[str, Any]) -> bool:
    """历史外部评审只在协议身份明确时可比，允许已停用的本机格式。"""
    judge = profile.get("judge")
    if not isinstance(judge, dict):
        return False
    local = judge.get("localReviewFormat")
    if judge.get("provider") == "openai-compatible" and isinstance(local, str):
        return local.startswith("ref-v") and local[5:].isdigit() and "reviewProtocol" not in judge
    protocol = judge.get("reviewProtocol")
    return protocol in _READABLE_REVIEW_PROTOCOLS and str(profile.get("profileId")).endswith(f"-{protocol}")


def provider_profile_digest(profile: dict[str, Any]) -> str:
    """绑定完整派发配置；键顺序不影响指纹，字段和值的变化均需重新采样。"""
    payload = json.dumps(
        profile, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


_LOCAL_OR_MOCK_ASR_PROVIDERS = frozenset({"local-sherpa", "mock"})


def is_snapshot_profile_valid(
    snapshot_profile: Any,
    pack_profile: dict[str, Any],
    *,
    dispatched_profile: dict[str, Any] | None = None,
) -> bool:
    """校验提交快照冻结的 provider_profile 是否完整且未发生非法漂移。

    - 快照必须包含非空的 ``profileId``、``actor`` 与 ``judge`` 字典，且 ``pack_profile`` 非空；
    - 写回阶段还必须与派发前读取到的副本完全一致；
    - 当 ``source`` 为 ``"byok"`` 或 ``"http"``（运行时解析）时，允许与发布包默认配置不同；
    - 本地允许冻结模拟评审的演示版本。其余除 ``asr`` 外的字段须与 ``pack_profile`` 完全一致，
      且 ``asr`` 与 ``pack_profile["asr"]`` 一致或为合法的 ``local-sherpa`` / ``mock`` 槽位覆盖。
    """
    if not isinstance(snapshot_profile, dict) or not snapshot_profile:
        return False
    if not isinstance(pack_profile, dict) or not pack_profile:
        return False
    profile_id = snapshot_profile.get("profileId")
    if not isinstance(profile_id, str) or not profile_id.strip():
        return False
    if not isinstance(snapshot_profile.get("actor"), dict) or not isinstance(
        snapshot_profile.get("judge"), dict
    ):
        return False
    if dispatched_profile is not None and snapshot_profile != dispatched_profile:
        return False
    # The interpretation of a saved result is bound to this exact local
    # protocol, independently of the default used to create future profiles.
    judge = snapshot_profile["judge"]
    # 比较键沿用 profileId，故必须成对验证版本后缀和冻结配置。
    if "reviewProtocol" in snapshot_profile["actor"]:
        return False
    if "-rev-v" in profile_id or "reviewProtocol" in judge:
        protocol = judge.get("reviewProtocol")
        if (protocol not in _READABLE_REVIEW_PROTOCOLS or not uses_cloud_review(judge)
                or not profile_id.endswith(f"-{protocol}") or "localReviewFormat" in judge):
            return False
        profile_id = profile_id.removesuffix(f"-{protocol}")
        source = snapshot_profile.get("source")
        if judge.get("provider") == "chatgpt-plan" or judge.get("textFormat") == DEEPSEEK_JSON:
            if judge.get("claimCheck") != CLAIM_CHECK:
                return False
        elif (source not in ("byok", "http") or profile_id != f"{source}-openai-compatible"
              or snapshot_profile.get("status") != "approved"):
            return False
    suffix = f"-{CLAIM_CHECK}"
    if "claimCheck" in snapshot_profile["actor"]:
        return False
    if profile_id.endswith(suffix) or "claimCheck" in judge:
        if (judge.get("claimCheck") != CLAIM_CHECK or not profile_id.endswith(suffix)
                or (snapshot_profile.get("source") != "chatgpt-plan" and judge.get("textFormat") != DEEPSEEK_JSON)):
            return False
        profile_id = profile_id.removesuffix(suffix)
    for slot in (snapshot_profile["actor"], judge):
        if "textFormat" in slot and not (
            slot["textFormat"] == DEEPSEEK_JSON
            and slot.get("provider") == "openai-compatible"
            and deepseek_chat(str(slot.get("baseUrl", "")), str(slot.get("modelId", "")))
            and not slot.get("localReviewFormat")
        ):
            return False
    if profile_id.endswith(f"-{DEEPSEEK_JSON}") or judge.get("textFormat") == DEEPSEEK_JSON:
        source = snapshot_profile.get("source")
        return (
            source in ("http", "byok")
            and profile_id == (f"{source}-{DEEPSEEK_JSON}" if judge.get("claimCheck")
                               else f"{source}-openai-compatible-{DEEPSEEK_JSON}")
            and snapshot_profile.get("status") == "approved"
            and judge.get("textFormat") == DEEPSEEK_JSON
            and judge.get("timeoutMs") == 90000 and judge.get("maxOutputTokens") == 4096
        )
    fmt = judge.get("localReviewFormat")
    if profile_id.endswith(("-ref-v5", "-ref-v6", "-ref-v7")) or fmt in ("ref-v5", "ref-v6", "ref-v7"):
        source = snapshot_profile.get("source")
        return (
            source in ("http", "byok")
            and fmt in ("ref-v5", "ref-v6", "ref-v7")
            and profile_id == f"{source}-openai-compatible-{fmt}"
            and snapshot_profile.get("status") == "approved"
            and judge.get("provider") == "openai-compatible"
            and local_qwen35(str(judge.get("baseUrl", "")), str(judge.get("modelId", "")), allow_local=True)
        )
    if snapshot_profile.get("source") == "chatgpt-plan":
        actor, judge = snapshot_profile["actor"], snapshot_profile["judge"]
        return (
            profile_id == "chatgpt-plan" and snapshot_profile.get("status") == "approved"
            and actor.get("provider") == judge.get("provider") == "chatgpt-plan"
            and all(isinstance(actor.get(k), str) and actor[k] and actor[k] == judge.get(k)
                    for k in ("connectionId", "modelId"))
            and all(isinstance(cfg.get("timeoutMs"), int) and 0 < cfg["timeoutMs"] <= 90000
                    for cfg in (actor, judge))
        )
    if snapshot_profile.get("source") in {"byok", "http"}:
        return True
    if snapshot_profile == pack_profile:
        return True
    if not isinstance(pack_profile.get("actor"), dict) or not isinstance(
        pack_profile.get("judge"), dict
    ):
        return False
    snapshot_without_asr = {k: v for k, v in snapshot_profile.items() if k != "asr"}
    pack_without_asr = {k: v for k, v in pack_profile.items() if k != "asr"}
    if (
        pack_profile["judge"].get("provider") == "mock"
        and snapshot_profile["judge"].get("modelId") in DEMO_MODELS
    ):
        pack_without_asr["judge"] = {
            **pack_profile["judge"], "modelId": snapshot_profile["judge"]["modelId"],
        }
    if snapshot_without_asr != pack_without_asr:
        return False
    snapshot_asr = snapshot_profile.get("asr")
    if snapshot_asr == pack_profile.get("asr"):
        return True
    return (
        isinstance(snapshot_asr, dict)
        and snapshot_asr.get("provider") in _LOCAL_OR_MOCK_ASR_PROVIDERS
    )
