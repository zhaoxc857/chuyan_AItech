#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""发布包 digest 计算助手（仅依赖标准库）。

规则（与 contracts/README.md 冻结规则第 4 条一致）：
  1. 取发布包的 `content` 对象；
  2. 递归按 Unicode 码点排序对象键，紧凑序列化（`,` 与 `:`，不转义非 ASCII）；
  3. 取 UTF-8 字节的 sha256，输出 `sha256:<64 位小写十六进制>`。

这是 RFC 8785（JCS）的**等价实现子集**：本仓库内容包只含字符串、整数、小数、布尔、null、
对象与数组，且小数均为最短往返表示，因此排序键 + 紧凑序列化即与 JCS 一致。
若未来引入浮点精度敏感字段，请改用一个完整的 JCS 实现并更新本文件说明。

用法：
    python contracts/tools/pack_digest.py contracts/fixtures/c01-release-pack.json
    python contracts/tools/pack_digest.py --write contracts/fixtures/c01-release-pack.json

注意：只接受**已组装**（内联 content）的发布包。content/ 下的发布清单用 parts 引用各部件，
对本工具不可见——它只管组装后整包的 digest；清单侧由
content/tools/validate_content.py 组装后校验（会比对实算值与清单声明值）。
"""

from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path


def canonical(value) -> str:
    """JCS 等价的规范化序列化（键排序 + 紧凑分隔符 + 不转义非 ASCII）。"""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"非有限浮点数无法进行 JCS 规范化: {value!r}")
        if value == 0.0:
            return "0"
        # 最短往返表示，与 ECMAScript Number::toString 对齐
        text = repr(value)
        return text
    if isinstance(value, list):
        return "[" + ",".join(canonical(item) for item in value) + "]"
    if isinstance(value, dict):
        parts = []
        for key in sorted(value.keys()):
            if not isinstance(key, str):
                raise TypeError(f"对象键必须是字符串: {key!r}")
            parts.append(json.dumps(key, ensure_ascii=False) + ":" + canonical(value[key]))
        return "{" + ",".join(parts) + "}"
    raise TypeError(f"不支持的类型: {type(value).__name__}")


def digest_of(pack: dict) -> str:
    if "content" not in pack:
        raise ValueError(
            "该文件没有 content 字段：content/ 下的发布清单用 parts 引用各部件，"
            "必须先组装成发布包再计算 digest（content/tools/validate_content.py 的 assemble 即做此事），"
            "否则会算出 canonical(null) 的假 digest。"
        )
    payload = canonical(pack.get("content"))
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def main(argv: list[str]) -> int:
    args = [item for item in argv[1:] if not item.startswith("--")]
    write_back = "--write" in argv
    if len(args) != 1:
        print(__doc__)
        return 2
    path = Path(args[0])
    try:
        pack = json.loads(path.read_text(encoding="utf-8"))
        digest = digest_of(pack)
    except ValueError as exc:
        print(f"{path}: 无法计算 digest——{exc}")
        return 2
    current = pack.get("digest")
    if current == digest:
        print(f"{path}: digest 已是最新 {digest}")
    else:
        print(f"{path}: 计算得到 {digest}")
        if current:
            print(f"  当前值   {current}")
            print("  提示：占位值或过期值；发布前必须用本工具重算。")
    if write_back and current != digest:
        pack["digest"] = digest
        path.write_text(
            json.dumps(pack, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(f"  已写回 {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
