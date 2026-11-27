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
