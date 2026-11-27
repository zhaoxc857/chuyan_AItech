"""QA 专用供应商替身：在联调中复现「错引」这类**供应商侧缺陷输出**。

为什么需要它：``career_sim.providers.mock`` 的故障注入只覆盖两类——
技术故障（超时/异常/输出不可解析）与**供应商自报**的评审拒收。要验证
docs/delivery-and-study.md「首个联合验收」里的「一条错引不能成为报告证据」，
需要的是**评审真的把一条对不上句段的短引当成证据交上来**，再由服务端
``domain/evidence.py::verify_judge_criteria`` 拒收。这个替身只改短引文本，
其余全部走真实 mock 逻辑，因此被拒收的路径与真实供应商出错时完全一致。
"""

from __future__ import annotations

from career_sim.providers.base import JudgeProvider
from career_sim.providers.mock import MockJudgeProvider

#: 目标指标：options_compare 阶段的绑定行为（probe.options.owner → D4.3）。
TARGET_CODE = "D4.3"

#: 错引：不出现在任何学生作答句段中的短引。
BAD_QUOTE = "这一段引文并不出现在学生作答的任何句段中，属于典型错引。"


class MisquoteJudgeProvider(MockJudgeProvider):
    """把 ``TARGET_CODE`` 的证据短引替换成句段内无法唯一匹配的错引。"""

    def review(self, request):  # noqa: ANN001 - 与基类同签名
        output = super().review(request)
        for criterion in output.criteria:
            if (
                criterion.code == TARGET_CODE
                and criterion.status == "observed"
                and criterion.evidence
            ):
                criterion.evidence[0].quote = BAD_QUOTE
        return output


def build_judge(kind: str) -> JudgeProvider:
    """按名字构造评审适配器（QA 脚本用）。"""
    kind = (kind or "").strip()
    if kind in {"", "healthy"}:
        return MockJudgeProvider()
    if kind.startswith("timeout"):
        return MockJudgeProvider(faults=[kind])
    if kind.startswith("misquote"):
        return MisquoteJudgeProvider()
    raise ValueError(f"未知 QA judge 类型: {kind}")


__all__ = ["BAD_QUOTE", "MisquoteJudgeProvider", "TARGET_CODE", "build_judge"]
