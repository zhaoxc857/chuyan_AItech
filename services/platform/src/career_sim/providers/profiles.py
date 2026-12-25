"""供应商配置指纹；只绑定发布元数据，不读取系统凭据或触发调用。"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from career_sim.providers.demo import DEMO_MODEL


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
        and snapshot_profile["judge"].get("modelId") == DEMO_MODEL
    ):
        pack_without_asr["judge"] = {**pack_profile["judge"], "modelId": DEMO_MODEL}
    if snapshot_without_asr != pack_without_asr:
        return False
    snapshot_asr = snapshot_profile.get("asr")
    if snapshot_asr == pack_profile.get("asr"):
        return True
    return (
        isinstance(snapshot_asr, dict)
        and snapshot_asr.get("provider") in _LOCAL_OR_MOCK_ASR_PROVIDERS
    )
