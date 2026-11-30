"""供应商配置指纹；只绑定发布元数据，不读取系统凭据或触发调用。"""

from __future__ import annotations

import hashlib
import json
from typing import Any


def provider_profile_digest(profile: dict[str, Any]) -> str:
    """绑定完整派发配置；键顺序不影响指纹，字段和值的变化均需重新采样。"""
    payload = json.dumps(
        profile, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def is_snapshot_profile_valid(
    snapshot_profile: Any,
    pack_profile: dict[str, Any],
    *,
    dispatched_profile: dict[str, Any] | None = None,
) -> bool:
    """校验提交快照冻结的 provider_profile 是否完整且未发生非法漂移。

    - 快照必须包含非空的 ``profileId``、``actor`` 与 ``judge`` 字典；
    - 写回阶段还必须与派发前读取到的副本完全一致；
    - 当 ``source`` 为 ``"byok"`` 或 ``"http"``（运行时解析）时，允许与发布包默认配置不同；
      否则（pack/mock 基线）仍要求与 ``pack_profile`` 完全一致。
    """
    if not isinstance(snapshot_profile, dict) or not snapshot_profile:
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
    return snapshot_profile == pack_profile
