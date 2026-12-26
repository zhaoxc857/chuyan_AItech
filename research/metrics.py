"""研究指标定义与统计桩（仅标准库，无数据文件）。

对应 docs/delivery-and-study.md §4.1（内容效度/可靠性/AI 对人一致性）与 §4.2
（四周前后测主研究）。本模块**只做计算与口径定义**：

- 不读取平台数据库、不读取任何作答/报告原文；
- 输入是「已去标识的测量表」（CSV：一行一个受试者 × 测量点）；
- 所有函数都可被独立复算（预注册分析脚本的可执行部分）。

为什么自己实现而不用 scipy：研究环境未必装得齐科学计算栈，而这里需要的四个量
（α、ICC(A,1)、ANCOVA 效应量、覆盖率和采样拒收率）均使用标准库复算，
且**口径必须与预注册文本逐字对应**——借用库函数反而容易在自由度/分母上悄悄不一致。

用法::

    python research/metrics.py --self-test
    python research/metrics.py alpha --csv m.csv --items D1,D2,D3,D4,D5,D6
    python research/metrics.py icc  --csv m.csv --target overall --raters r1,r2
    python research/metrics.py ancova --csv m.csv --post post --pre pre --group arm
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
import re
from decimal import Decimal
import sys
from numbers import Integral, Real
from pathlib import Path
from typing import Any, Iterable, Sequence

# ---------------------------------------------------------------------------
# 基础统计
# ---------------------------------------------------------------------------


def mean(values: Iterable[float]) -> float:
    items = list(values)
    if not items:
        raise ValueError("mean() 需要非空序列")
    return sum(items) / len(items)


def variance(values: Iterable[float], *, ddof: int = 1) -> float:
    """样本方差（默认 ddof=1，与 α/ICC 的无偏估计口径一致）。"""
    items = list(values)
    if len(items) - ddof <= 0:
        raise ValueError("方差所需观测数不足")
    mu = mean(items)
    return sum((item - mu) ** 2 for item in items) / (len(items) - ddof)


def covariance(xs: Sequence[float], ys: Sequence[float]) -> float:
    if len(xs) != len(ys):
        raise ValueError("协方差需要等长序列")
    if len(xs) < 2:
        raise ValueError("协方差至少需要 2 个观测")
    mx, my = mean(xs), mean(ys)
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (len(xs) - 1)


def _measurement_matrix(matrix: Sequence[Sequence[float]]) -> list[list[float]]:
    """α/ICC 共用完整矩阵契约；异常不包含单元格原值，不静默插补或删行。"""
    text_types = (str, bytes, bytearray)
    if not isinstance(matrix, Sequence) or isinstance(matrix, text_types):
        raise ValueError("观测矩阵必须为二维数值序列")
    if len(matrix) < 2:
        raise ValueError("观测矩阵至少需要 2 个观测")

    result = []
    width = None
    for row in matrix:
        if not isinstance(row, Sequence) or isinstance(row, text_types):
            raise ValueError("观测矩阵的每行必须为数值序列")
        if width is None:
            width = len(row)
            if width < 2:
                raise ValueError("观测矩阵至少需要 2 列")
        if len(row) != width:
            raise ValueError("观测矩阵行列不齐")
        converted = []
        for value in row:
            if value is None:
                raise ValueError("存在缺失值：按预注册的缺失策略处理后再调用，不静默插补")
            if isinstance(value, bool) or not isinstance(value, Real):
                raise ValueError("观测矩阵只接受有限实数，不接受布尔值或数值字符串")
            try:
                number = float(value)
            except (OverflowError, TypeError, ValueError):
                raise ValueError("观测值超出有限浮点范围") from None
            if not math.isfinite(number):
                raise ValueError("观测矩阵只接受有限实数")
            converted.append(number)
        result.append(converted)
    return result


def _reliability_finite(value: float, *, nonzero: bool = False) -> float:
    """可靠性计算的保守范围检查；不回显测量值，也不以零替代下溢量。"""
    if not math.isfinite(value) or (nonzero and value == 0):
        raise ValueError("可靠性中间计算超出有限浮点范围或非零量下溢为零")
    return value


def _reliability_mean_square(
    deviations: Iterable[float], *, weight: int = 1, divisor: int = 1,
) -> float:
    squares = (_reliability_finite(value * value, nonzero=value != 0) for value in deviations)
    squared_sum = _reliability_finite(weight * _reliability_finite(sum(squares)))
    return _reliability_finite(squared_sum / divisor, nonzero=squared_sum != 0)


# ---------------------------------------------------------------------------
# 1. Cronbach's α（内部一致性）
# ---------------------------------------------------------------------------


def cronbach_alpha(matrix: Sequence[Sequence[float]]) -> float:
    """Cronbach's α。

    ``matrix`` 是 ``n_ subjects × k_items`` 的**完整**观测（调用方负责缺失处理，
    本函数对含缺失的行直接报错——不静默插补，避免 α 被插补值抬高）。

    公式：``α = k / (k - 1) * (1 - Σ item_var / total_var)``。
    每列先减去该列首个观测，避免条目常数偏移在均值/总分中吞掉可表示的差异。
    中间量须有限，非零平方项/方差下溢为零时也以 ValueError 拒绝；不裁剪负 α。
    """
    return _alpha_validated(_measurement_matrix(matrix))


def _alpha_validated(matrix: list[list[float]]) -> float:
    n, k = len(matrix), len(matrix[0])
    origins = matrix[0]
    matrix = [[_reliability_finite(value - origin) for value, origin in zip(row, origins)]
              for row in matrix]

    def sample_variance(values):
        average = _reliability_finite(mean(values))
        return _reliability_mean_square((value - average for value in values), divisor=n - 1)

    item_variances = [sample_variance([row[j] for row in matrix]) for j in range(k)]
    total_scores = [_reliability_finite(sum(row)) for row in matrix]
    total_variance = sample_variance(total_scores)
    if total_variance == 0:
        raise ValueError("总分为常数，α 无定义")
    item_variance_sum = _reliability_finite(sum(item_variances))
    ratio = _reliability_finite(item_variance_sum / total_variance, nonzero=item_variance_sum != 0)
    return _reliability_finite((k / (k - 1)) * (1 - ratio))


# ---------------------------------------------------------------------------
# 2. ICC(A,1)（双向混合、绝对一致、单次测量）
# ---------------------------------------------------------------------------


def icc_a1(targets: Sequence[Sequence[float]]) -> dict[str, float]:
    """ICC(A,1)：双向混合、绝对一致、单次测量（固定 AI 配置与人评均分）。

    ``targets`` 是完整、有限实数的 ``n_targets × k_raters`` 矩阵，n、k 至少为 2。
    返回分子/分母分量，便于验收方复算；分母为 0 时无定义，负 ICC 原样保留：
    ``ICC(A,1) = (MS_R - MS_E) / (MS_R + (k - 1) * MS_E + k * (MS_C - MS_E) / n)``。
    中间量须有限；非零平方项/均方/分母项/系数下溢为零时以 ValueError 拒绝。均方保留原始
    计分单位的平方，不静默归一化分量，也不保证任意量级或病态矩阵的计算精度。
    """
    return _icc_validated(_measurement_matrix(targets))


def _icc_validated(targets: list[list[float]]) -> dict[str, float]:
    n, k = len(targets), len(targets[0])
    # 统一平移不改变平方和，先去掉公共大偏移，避免在原始量级上抵消小差异。
    origin = targets[0][0]
    targets = [[_reliability_finite(value - origin) for value in row] for row in targets]
    row_means = [_reliability_finite(mean(row)) for row in targets]
    col_means = [_reliability_finite(mean([row[j] for row in targets])) for j in range(k)]
    grand = _reliability_finite(mean(row_means))

    ms_rows = _reliability_mean_square((rm - grand for rm in row_means), weight=k, divisor=n - 1)
    ms_cols = _reliability_mean_square((cm - grand for cm in col_means), weight=n, divisor=k - 1)
    # 直接求残差平方和，不用总平方和相减或将负数裁成零来掩盖数值误差。
    ms_error = _reliability_mean_square(
        (value - row_means[i] - col_means[j] + grand
         for i, row in enumerate(targets) for j, value in enumerate(row)),
        divisor=(n - 1) * (k - 1),
    )
    # 与文档公式等价；n、k >= 2 时三项非负，避免再次相减导致分母消减。
    error_weight = k - 1 - k / n
    error_term = _reliability_finite(
        error_weight * ms_error, nonzero=error_weight != 0 and ms_error != 0,
    )
    column_term = _reliability_finite(k * ms_cols / n, nonzero=ms_cols != 0)
    denominator = _reliability_finite(ms_rows + error_term + column_term)
    if denominator == 0:
        raise ValueError("该矩阵的 ICC(A,1) 分母为 0，ICC 无定义")
    numerator = ms_rows - ms_error
    icc = _reliability_finite(numerator / denominator, nonzero=numerator != 0)
    return {
        "icc_a1": icc,
        "ms_rows": ms_rows,
        "ms_cols": ms_cols,
        "ms_error": ms_error,
        "n": float(n),
        "k": float(k),
    }


# ---------------------------------------------------------------------------
# 3. ANCOVA 效应量 d（后测组间差 / 合并前测标准差）
# ---------------------------------------------------------------------------


def anova_effect_size(
    pre: Sequence[float], post: Sequence[float], group: Sequence[int]
) -> dict[str, float | str]:
    """后测 ANCOVA 的效应量 ``d``（分析草案的简化计算，不含推断统计）。

    模型（共同斜率）：``post = a + b·pre + c·I(实验组) + ε``。
    ``group`` 必须恰含两个非布尔整数标签；**较小值为对照组，较大值为实验组**，
    调用方须先按研究方案编码。标签仅表示组别，其数值间距不参与计算。
    ``c`` 为实验组减对照组的调整后差；调整后组均值按对照组/实验组顺序，
    取两组都位于总体前测均值处的期望值，保留已有四位小数字符串格式。

    ``d = c / sd(pre)``，其中 ``sd(pre)`` 是全体观测的前测标准差（ddof=1），
    不是组内合并 SD。输入须完整、等长、至少 4 行，测量值遵守 α/ICC 的有限实数
    契约；不删行、不插补。前测恒定、完全共线或中间计算超出浮点范围时明确报错。
    非零缩放交叉积恢复斜率时若下溢为零，保守拒绝，不以假零斜率继续调整组差。
    已计算的组差非零、除以前测 SD 后效应量下溢为零时也拒绝；真零与可表示次正规 d 不受影响。

    简化边界：仅一个前测协变量、两组共同斜率。分析草案中的分层/题组因素、
    p 值及置信区间未在此实现；本函数不替代完整、获准并冻结的研究分析。
    """
    for values in (pre, post, group):
        if not isinstance(values, Sequence) or isinstance(values, (str, bytes, bytearray)):
            raise ValueError("ANCOVA 输入必须为三个数值序列")
    if not (len(pre) == len(post) == len(group)):
        raise ValueError("三个序列必须等长")
    n = len(pre)
    if n < 4:
        raise ValueError("ANCOVA 至少需要 4 个观测")
    if any(isinstance(value, bool) or not isinstance(value, Integral) for value in group):
        raise ValueError("分组标签必须为非布尔整数")
    labels = sorted(set(group))
    if len(labels) != 2:
        raise ValueError("主比较预设两组；多组用预注册的次要比较与 Holm 校正")
    measurements = _measurement_matrix(list(zip(pre, post)))
    pre = [row[0] for row in measurements]
    post = [row[1] for row in measurements]
    arms = [[i for i, label in enumerate(group) if label == arm] for arm in labels]

    def centered(values):
        # 局部去偏移后再求均值，保留组内小差异；除以 n 后求和以避免均值求和溢出。
        origin = values[0]
        deltas = [value - origin for value in values]
        if not all(math.isfinite(value) for value in deltas):
            raise ValueError("ANCOVA 中间计算超出有限浮点范围")
        average = math.fsum(value / len(values) for value in deltas)
        residuals = [value - average for value in deltas]
        return residuals, origin + average

    try:
        # 整体平移不改变斜率、组间差和 SD，且避免最终调整均值中的大数抵消。
        outcome_origin = post[0]
        pre = [value - pre[0] for value in pre]
        post = [value - outcome_origin for value in post]
        pre_centered, _ = centered(pre)
        pre_sd = math.hypot(*(value / math.sqrt(n - 1) for value in pre_centered))
        if pre_sd == 0:
            raise ValueError("前测标准差为 0，效应量无定义")

        # 去掉各组均值再回归，与截距 + 前测 + 二元分组的 OLS 等价；不相减行列式。
        x, y, pre_means, post_means = [], [], [], []
        for indices in arms:
            within_pre, pre_mean = centered([pre[i] for i in indices])
            within_post, post_mean = centered([post[i] for i in indices])
            x.extend(within_pre)
            y.extend(within_post)
            pre_means.append(pre_mean)
            post_means.append(post_mean)
        x_scale, y_scale = max(abs(value) for value in x), max(abs(value) for value in y)
        if x_scale == 0:
            raise ValueError("前测与分组共线，ANCOVA 不可识别")
        # 先缩放再做点积，避免平方和随计分单位缩放而下溢/上溢。
        x_unit = [value / x_scale for value in x]
        y_unit = [value / (y_scale or 1.0) for value in y]
        cross = math.fsum(left * right for left, right in zip(x_unit, y_unit))
        slope = (cross / math.fsum(value * value for value in x_unit)
                 * (y_scale / x_scale)) if cross else 0.0
        # 非零协变恢复成假零斜率会丢失仍可表示的组差校正项；真正零斜率不受影响。
        if cross != 0 and slope == 0:
            raise ValueError("ANCOVA 非零斜率下溢为零，超出有限浮点范围")
        group_effect = math.fsum((post_means[1] - post_means[0],
                                  -slope * (pre_means[1] - pre_means[0])))
        effect_d = group_effect / pre_sd
        if group_effect != 0 and effect_d == 0:
            raise ValueError("ANCOVA 非零效应量下溢为零，超出有限浮点范围")
        mean_post = math.fsum(value / n for value in post)
        # 总体前测均值下的调整均值；以组比例表示，避免还原巨大截距再抵消。
        adjusted = [outcome_origin + (mean_post - len(arms[1]) / n * group_effect),
                    outcome_origin + (mean_post + len(arms[0]) / n * group_effect)]
    except (OverflowError, ZeroDivisionError):
        raise ValueError("ANCOVA 中间计算超出有限浮点范围") from None
    if not all(math.isfinite(value) for value in (slope, group_effect, effect_d, pre_sd, *adjusted)):
        raise ValueError("ANCOVA 中间计算超出有限浮点范围")

    return {
        "d": effect_d,
        "adjusted_group_means": f"{adjusted[0]:.4f}/{adjusted[1]:.4f}",
        "pooled_pre_sd": pre_sd,
        "slope": slope,
        "group_effect": group_effect,
    }


# ---------------------------------------------------------------------------
# 4. 覆盖率 / 采样拒收率（评分质量监测）
# ---------------------------------------------------------------------------


def coverage_and_abstention(
    bound: int, observed: int, required: int, required_observed: int, rejected: int,
    *, sampled: int,
) -> dict[str, float]:
    """分别计算报告指标覆盖率与采样候选条目的拒收率，不接数据库。

    前四项对应同一报告（或同口径报告汇总）的 ``report.coverage`` 计数：
    必需指标是绑定指标的子集，required_observed 是必需指标与已观察指标的交集。
    bound 必须为正；没有必需指标时返回 0.0，与后端聚合函数的零分母约定一致，
    不表示已完成覆盖（当前报告 Schema 仍要求 requiredCriteria >= 1）。

    rejected 与必填的关键字参数 sampled 均按候选条目计数，而非报告指标数或采样
    槽位数。调用方须先冻结所选成功槽位/筛选范围；sampled 为该范围内 accepted
    与 rejected 条目总数，rejected 为其中被拒收的条目数。全量统计可用对应成功
    assessment_samples 的 accepted_count + rejected_count 与 rejected_count 求和；
    同一指标跨槽位可重复计数，供应商自报拒收也包含在内，不按指标去重。

    六项计数必须为非布尔整数且非负，sampled 必须为正；空采样的拒收率无定义，
    不以 0% 冒充已验证。rejected 可以超过 bound，也可与最终 observed 重叠，
    但不能超过 sampled。本函数保留历史名称，不单独估计“未观察到”的弃权率。
    """
    for count in (bound, observed, required, required_observed, rejected, sampled):
        if isinstance(count, bool) or not isinstance(count, Integral) or count < 0:
            raise ValueError("覆盖率计数必须为非负、非布尔整数")
    if bound == 0:
        raise ValueError("绑定指标数必须为正")
    if observed > bound or required > bound:
        raise ValueError("已观察指标数和必需指标数不能超过绑定指标数")
    if required_observed > min(required, observed):
        raise ValueError("必需已观察指标数不能超过必需指标数或已观察指标数")
    if observed - required_observed > bound - required:
        raise ValueError("非必需已观察指标数不能超过非必需绑定指标数")
    if sampled == 0:
        raise ValueError("采样候选条目总数必须为正；空采样的拒收率无定义")
    if rejected > sampled:
        raise ValueError("拒收条目数不能超过同范围采样候选条目总数")
    return {
        "coverage_ratio": observed / bound,
        "required_coverage_ratio": (required_observed / required) if required else 0.0,
        "rejection_rate": rejected / sampled,
    }


# ---------------------------------------------------------------------------
# 5. 纯标准库分布函数（不完全 Beta / F / Student-t，精度 < 1e-12）
# ---------------------------------------------------------------------------


def _validate_real_scalar(value: Any, name: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{name} 必须为有限实数")
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError):
        raise ValueError(f"{name} 超出有限浮点范围") from None
    if not math.isfinite(number):
        raise ValueError(f"{name} 必须为有限实数")
    if positive and number <= 0.0:
        raise ValueError(f"{name} 必须大于 0")
    return number


def _validate_confidence(confidence: Any) -> float:
    conf = _validate_real_scalar(confidence, "confidence")
    if not (0.0 < conf < 1.0):
        raise ValueError("confidence 必须在 (0, 1) 开区间内")
    return conf


def _betainc_cf(a: float, b: float, x: float) -> float:
    """Modified Lentz continued fraction for regularized incomplete beta I_x(a, b)."""
    maxit = 1000
    eps = 3e-15
    fpmin = 1e-300

    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d

    for m in range(1, maxit + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c

        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def betainc(a: float, b: float, x: float) -> float:
    """正则化不完全 Beta 函数 I_x(a, b)（纯标准库 Lentz 连分式 + 对称变换）。"""
    a_val = _validate_real_scalar(a, "a", positive=True)
    b_val = _validate_real_scalar(b, "b", positive=True)
    x_val = _validate_real_scalar(x, "x")
    if x_val <= 0.0:
        return 0.0
    if x_val >= 1.0:
        return 1.0

    if x_val > (a_val + 1.0) / (a_val + b_val + 2.0):
        return 1.0 - betainc(b_val, a_val, 1.0 - x_val)

    log_bt = (
        math.lgamma(a_val + b_val)
        - math.lgamma(a_val)
        - math.lgamma(b_val)
        + a_val * math.log(x_val)
        + b_val * math.log1p(-x_val)
    )
    if log_bt < -745.0:
        return 0.0
    bt = math.exp(log_bt)
    result = bt * _betainc_cf(a_val, b_val, x_val) / a_val
    return min(1.0, max(0.0, result))


def f_sf(f_val: float, d1: float, d2: float) -> float:
    """F(d1, d2) 分布上尾生存函数 P(F >= f_val)。"""
    f_num = _validate_real_scalar(f_val, "f_val")
    df1 = _validate_real_scalar(d1, "d1", positive=True)
    df2 = _validate_real_scalar(d2, "d2", positive=True)
    if f_num <= 0.0:
        return 1.0
    a = 0.5 * df1
    b = 0.5 * df2
    ratio = df2 / df1
    if f_num >= ratio:
        inv = ratio / f_num
        one_minus_x = inv / (1.0 + inv)
        return betainc(b, a, one_minus_x)
    scaled = (df1 / df2) * f_num
    x = scaled / (1.0 + scaled)
    if x <= (a + 1.0) / (a + b + 2.0):
        return 1.0 - betainc(a, b, x)
    one_minus_x = 1.0 / (1.0 + scaled)
    return betainc(b, a, one_minus_x)


def f_cdf(f_val: float, d1: float, d2: float) -> float:
    """F(d1, d2) 分布累积函数 P(F <= f_val)。"""
    f_num = _validate_real_scalar(f_val, "f_val")
    df1 = _validate_real_scalar(d1, "d1", positive=True)
    df2 = _validate_real_scalar(d2, "d2", positive=True)
    if f_num <= 0.0:
        return 0.0
    if f_num > df2 / df1:
        return 1.0 - f_sf(f_num, df1, df2)
    scaled = (df1 / df2) * f_num
    x = scaled / (1.0 + scaled)
    return betainc(0.5 * df1, 0.5 * df2, x)


def f_ppf(p: float, d1: float, d2: float) -> float:
    """F(d1, d2) 分布分位点函数（有界区间二分，无溢出发散风险）。"""
    prob = _validate_real_scalar(p, "p")
    if not (0.0 < prob < 1.0):
        raise ValueError("分位点 p 必须在 (0, 1) 开区间内")
    df1 = _validate_real_scalar(d1, "d1", positive=True)
    df2 = _validate_real_scalar(d2, "d2", positive=True)

    if prob <= 0.5:
        lo, hi = 0.0, 1.0
        for _ in range(95):
            mid = 0.5 * (lo + hi)
            if mid == lo or mid == hi:
                break
            if betainc(0.5 * df1, 0.5 * df2, mid) < prob:
                lo = mid
            else:
                hi = mid
        x = 0.5 * (lo + hi)
        if x >= 1.0:
            raise ValueError("F 分位点超出有限浮点范围")
        val = (df2 / df1) * (x / (1.0 - x))
    else:
        target = 1.0 - prob
        lo, hi = 0.0, 1.0
        for _ in range(95):
            mid = 0.5 * (lo + hi)
            if mid == lo or mid == hi:
                break
            if betainc(0.5 * df2, 0.5 * df1, mid) < target:
                lo = mid
            else:
                hi = mid
        u = 0.5 * (lo + hi)
        if u <= 0.0:
            raise ValueError("F 分位点超出有限浮点范围")
        val = (df2 / df1) * ((1.0 - u) / u)
    if not math.isfinite(val):
        raise ValueError("F 分位点超出有限浮点范围")
    return val


def t_two_sided_p(t_val: float, df: float) -> float:
    """Student-t(df) 分布双侧 p 值 P(|T| >= |t_val|)。"""
    t_num = _validate_real_scalar(t_val, "t_val")
    df_val = _validate_real_scalar(df, "df", positive=True)
    if t_num == 0.0:
        return 1.0
    z = abs(t_num) / math.sqrt(df_val)
    if z >= 1.0:
        if z > 1e150:
            return 0.0
        inv_z2 = (1.0 / z) ** 2
        u = inv_z2 / (1.0 + inv_z2)
    else:
        u = 1.0 / (1.0 + z * z)
    return betainc(0.5 * df_val, 0.5, u)


def t_cdf(t_val: float, df: float) -> float:
    """Student-t(df) 分布累积函数 P(T <= t_val)。"""
    t_num = _validate_real_scalar(t_val, "t_val")
    df_val = _validate_real_scalar(df, "df", positive=True)
    p_two = t_two_sided_p(t_num, df_val)
    if t_num >= 0.0:
        return 1.0 - 0.5 * p_two
    return 0.5 * p_two


def t_ppf(p: float, df: float) -> float:
    """Student-t(df) 分布分位点函数。"""
    prob = _validate_real_scalar(p, "p")
    if not (0.0 < prob < 1.0):
        raise ValueError("分位点 p 必须在 (0, 1) 开区间内")
    df_val = _validate_real_scalar(df, "df", positive=True)
    if prob == 0.5:
        return 0.0
    q = 2.0 * (1.0 - prob) if prob > 0.5 else 2.0 * prob
    lo, hi = 0.0, 1.0
    for _ in range(95):
        mid = 0.5 * (lo + hi)
        if mid == lo or mid == hi:
            break
        if betainc(0.5 * df_val, 0.5, mid) < q:
            lo = mid
        else:
            hi = mid
    u = 0.5 * (lo + hi)
    if u <= 0.0:
        raise ValueError("Student-t 分位点超出有限浮点范围")
    mag = math.sqrt(df_val * ((1.0 - u) / u))
    if not math.isfinite(mag):
        raise ValueError("Student-t 分位点超出有限浮点范围")
    return mag if prob > 0.5 else -mag


# ---------------------------------------------------------------------------
# 6. 置信区间、完整 ANCOVA 推断与 Holm-Bonferroni 校正
# ---------------------------------------------------------------------------


def cronbach_alpha_ci(
    matrix: Sequence[Sequence[float]],
    *,
    confidence: float = 0.95,
) -> dict[str, float]:
    """Cronbach's α 及 Feldt (1965) 精确 F 分布置信区间。"""
    conf = _validate_confidence(confidence)
    validated = _measurement_matrix(matrix)
    alpha = cronbach_alpha(validated)
    n, k = len(validated), len(validated[0])
    df1 = n - 1
    df2 = (n - 1) * (k - 1)

    if alpha == 1.0:
        ci_low = 1.0
        ci_high = 1.0
    else:
        gamma = 1.0 - conf
        f_upper = f_ppf(1.0 - gamma / 2.0, df1, df2)
        f_lower_inv = f_ppf(1.0 - gamma / 2.0, df2, df1)
        one_minus_alpha = 1.0 - alpha
        ci_low = _reliability_finite(1.0 - one_minus_alpha * f_upper)
        ci_high = _reliability_finite(1.0 - one_minus_alpha / f_lower_inv)

    return {
        "alpha": alpha,
        "ci_low": ci_low,
        "ci_high": ci_high,
        "confidence": conf,
        "n": float(n),
        "k": float(k),
        "df1": float(df1),
        "df2": float(df2),
    }


def icc_a1_ci(
    targets: Sequence[Sequence[float]],
    *,
    confidence: float = 0.95,
) -> dict[str, float]:
    """ICC(A,1) 及 McGraw & Wong (1996) Table 7 Satterthwaite F 置信区间。"""
    conf = _validate_confidence(confidence)
    res = icc_a1(targets)
    rho = res["icc_a1"]
    ms_r = res["ms_rows"]
    ms_c = res["ms_cols"]
    ms_e = res["ms_error"]
    n = int(res["n"])
    k = int(res["k"])

    if ms_e == 0.0 and ms_c == 0.0:
        return {
            **res,
            "ci_low": 1.0,
            "ci_high": 1.0,
            "confidence": conf,
            "df_num": float(n - 1),
            "df_den": float((n - 1) * (k - 1)),
        }

    if ms_r <= 0.0:
        raise ValueError("目标间均方为 0，ICC(A,1) 置信区间无定义")

    if rho >= 1.0:
        return {
            **res,
            "ci_low": 1.0,
            "ci_high": 1.0,
            "confidence": conf,
            "df_num": float(n - 1),
            "df_den": float((n - 1) * (k - 1)),
        }

    one_minus_rho = 1.0 - rho
    if one_minus_rho <= 0.0:
        raise ValueError("ICC(A,1) Satterthwaite 自由度无定义")

    a = (k * rho) / (n * one_minus_rho)
    b = 1.0 + (k * rho * (n - 1)) / (n * one_minus_rho)
    num_v = (a * ms_c + b * ms_e) ** 2
    den_v = ((a * ms_c) ** 2) / (k - 1) + ((b * ms_e) ** 2) / ((n - 1) * (k - 1))
    if not math.isfinite(num_v) or not math.isfinite(den_v) or den_v <= 0.0:
        raise ValueError("ICC(A,1) Satterthwaite 自由度无定义")
    v = num_v / den_v
    if not math.isfinite(v) or v <= 0.0:
        raise ValueError("ICC(A,1) Satterthwaite 自由度无定义")

    gamma = 1.0 - conf
    f_star_low = f_ppf(1.0 - gamma / 2.0, n - 1, v)
    f_star_high = f_ppf(1.0 - gamma / 2.0, v, n - 1)
    tail = k * ms_c + (k * n - k - n) * ms_e
    denom_low = n * ms_r + f_star_low * tail
    denom_high = n * f_star_high * ms_r + tail
    if denom_low == 0.0 or denom_high == 0.0:
        raise ValueError("ICC(A,1) 置信区间分母为 0")

    ci_low = (n * (ms_r - f_star_low * ms_e)) / denom_low
    ci_high = (n * (f_star_high * ms_r - ms_e)) / denom_high
    if not math.isfinite(ci_low) or not math.isfinite(ci_high):
        raise ValueError("ICC(A,1) 置信区间超出有限浮点范围")

    return {
        **res,
        "ci_low": ci_low,
        "ci_high": ci_high,
        "confidence": conf,
        "df_num": float(n - 1),
        "df_den": float(v),
    }


def participant_bootstrap(
    clusters: Sequence[Sequence[Sequence[float]]], *, confidence: float, is_icc: bool,
) -> dict[str, Any]:
    """输入按受试者分组的矩阵。只在校验完整矩阵后，整组复用已验证的只读行。"""
    confidence = _validate_confidence(confidence)
    if len(clusters) < 2 or any(not group for group in clusters):
        raise ValueError("至少需要两位有完整观测的受试者")
    rows = _measurement_matrix([row for group in clusters for row in group])
    source = iter(rows)
    groups = [[next(source) for _ in group] for group in clusters]
    result: dict[str, Any] = {
        "status": "undefined", "participants": len(groups),
        "n": len(rows), "k": len(rows[0]), "confidence": confidence,
    }
    draws, seed = 1000, 20261226
    result.update(intervalMethod="participant_bootstrap", draws=draws, seed=seed)
    if is_icc:
        result.update(_icc_validated(rows))
    else:
        result["alpha"] = _alpha_validated(rows)

    rng = random.Random(seed)
    estimates = []
    for _ in range(draws):
        sample = [row for group in rng.choices(groups, k=len(groups)) for row in group]
        try:
            estimates.append(_icc_validated(sample)["icc_a1"] if is_icc else _alpha_validated(sample))
        except ValueError:
            # 常数样本可能无法计算。计入无定义次数，不补抽，不按零值处理。
            continue
    result["undefinedDraws"] = draws - len(estimates)
    # 比较抽样次数，避免 95% 的单侧阈值在浮点运算中略大于 25/1000。
    tail_probability = (Decimal(1) - Decimal(str(confidence))) / 2
    tail_draws = tail_probability * draws
    if tail_draws < 1 or result["undefinedDraws"] >= tail_draws:
        return {**result, "reason": "重抽样无法支撑所选区间，已保留点估计和无定义次数"}
    tail = float(tail_probability)
    estimates.sort()

    def quantile(p: float) -> float:
        pos = p * (len(estimates) - 1)
        i = math.floor(pos)
        return estimates[i] + (estimates[math.ceil(pos)] - estimates[i]) * (pos - i)

    return {**result, "status": "ok", "ci_low": quantile(tail), "ci_high": quantile(1.0 - tail)}


def ancova_analysis(
    pre: Sequence[float],
    post: Sequence[float],
    group: Sequence[int],
    *,
    covariates: Sequence[Sequence[float]] | None = None,
    strata: Sequence[Sequence[str | int]] | None = None,
    confidence: float = 0.95,
) -> dict[str, float | str | int]:
    """完整 ANCOVA 推断统计（修正 Gram-Schmidt QR + 精确双侧 t/F p 值 + 95% CI）。"""
    conf = _validate_confidence(confidence)
    text_types = (str, bytes, bytearray)
    for values in (pre, post, group):
        if not isinstance(values, Sequence) or isinstance(values, text_types):
            raise ValueError("ANCOVA 输入必须为三个数值序列")
    if not (len(pre) == len(post) == len(group)):
        raise ValueError("三个序列必须等长")
    n = len(pre)
    if n < 4:
        raise ValueError("ANCOVA 至少需要 4 个观测")
    if any(isinstance(value, bool) or not isinstance(value, Integral) for value in group):
        raise ValueError("分组标签必须为非布尔整数")
    labels = sorted(set(group))
    if len(labels) != 2:
        raise ValueError("主比较预设两组；多组用预注册的次要比较与 Holm 校正")

    measurements = _measurement_matrix(list(zip(pre, post)))
    pre_vals = [row[0] for row in measurements]
    post_vals = [row[1] for row in measurements]
    group_ind = [1.0 if label == labels[1] else 0.0 for label in group]
    n_treat = sum(1 for val in group_ind if val == 1.0)
    n_ctrl = n - n_treat

    extra_cols: list[list[float]] = []
    if covariates is not None:
        if not isinstance(covariates, Sequence) or isinstance(covariates, text_types):
            raise ValueError("covariates 必须为数值序列的序列")
        for cov in covariates:
            if not isinstance(cov, Sequence) or isinstance(cov, text_types) or len(cov) != n:
                raise ValueError("每个协变量必须与输入序列等长")
            cov_col: list[float] = []
            for item in cov:
                cov_col.append(_validate_real_scalar(item, "协变量"))
            origin_cov = cov_col[0]
            shifted_cov = [val - origin_cov for val in cov_col]
            if not all(math.isfinite(val) for val in shifted_cov):
                raise ValueError("协变量中间计算超出有限浮点范围")
            extra_cols.append(shifted_cov)

    if strata is not None:
        if not isinstance(strata, Sequence) or isinstance(strata, text_types):
            raise ValueError("strata 必须为分层序列的序列")
        for stratum in strata:
            if not isinstance(stratum, Sequence) or isinstance(stratum, text_types) or len(stratum) != n:
                raise ValueError("每个分层变量必须与输入序列等长")
            normalized: list[str | int] = []
            for item in stratum:
                if isinstance(item, bool) or not isinstance(item, (str, Integral)):
                    raise ValueError("分层标签必须为非空字符串或非布尔整数")
                if isinstance(item, str) and not item.strip():
                    raise ValueError("分层标签不能为空字符串")
                normalized.append(item)
            levels = sorted(set(normalized), key=lambda x: (0, str(x)) if isinstance(x, str) else (1, int(x)))
            if len(levels) < 2:
                raise ValueError("分层变量至少需要 2 个不同水平")
            for level in levels[1:]:
                extra_cols.append([1.0 if val == level else 0.0 for val in normalized])

    k = 3 + len(extra_cols)
    df_res = n - k
    if df_res < 1:
        raise ValueError("ANCOVA 自由度不足（观测数必须大于参数个数）")

    # 平移原始量级，计算总体前测 SD（ddof=1）
    pre_origin = pre_vals[0]
    outcome_origin = post_vals[0]
    pre_shifted = [val - pre_origin for val in pre_vals]
    post_shifted = [val - outcome_origin for val in post_vals]
    if not all(math.isfinite(val) for val in pre_shifted + post_shifted):
        raise ValueError("ANCOVA 中间计算超出有限浮点范围")

    pre_mean_shift = math.fsum(val / n for val in pre_shifted)
    pre_centered = [val - pre_mean_shift for val in pre_shifted]
    pre_sd = math.hypot(*(val / math.sqrt(n - 1) for val in pre_centered))
    if not math.isfinite(pre_sd) or pre_sd == 0.0:
        raise ValueError("前测标准差为 0，效应量无定义")

    # 构造列矩阵 cols[j][row]，j=0 截距, j=1 pre, j=2 group, j>=3 extra
    cols: list[list[float]] = [
        [1.0] * n,
        pre_shifted,
        group_ind,
        *extra_cols,
    ]
    col_scales: list[float] = []
    scaled_cols: list[list[float]] = []
    for col in cols:
        scale = math.hypot(*col)
        if not math.isfinite(scale) or scale == 0.0:
            raise ValueError("设计矩阵存在零范数列或不可识别设计")
        col_scales.append(scale)
        scaled_cols.append([val / scale for val in col])

    # 两次重正交 Modified Gram-Schmidt QR（X_scaled = Q @ R_s）
    q_cols: list[list[float]] = [[0.0] * n for _ in range(k)]
    r_mat: list[list[float]] = [[0.0] * k for _ in range(k)]
    for j in range(k):
        v = list(scaled_cols[j])
        for _pass in range(2):
            for i in range(j):
                dot = math.fsum(q_cols[i][row] * v[row] for row in range(n))
                r_mat[i][j] += dot
                v = [v[row] - dot * q_cols[i][row] for row in range(n)]
        r_jj = math.hypot(*v)
        if not math.isfinite(r_jj) or r_jj <= 1e-11:
            raise ValueError("设计矩阵秩亏或存在共线，ANCOVA 不可识别")
        r_mat[j][j] = r_jj
        q_cols[j] = [val / r_jj for val in v]

    # 对 y 进行尺度归一化后再做投影与残差，防止 y 极小/极大时平方下溢或溢出
    y_mean_shift = math.fsum(val / n for val in post_shifted)
    y_centered = [val - y_mean_shift for val in post_shifted]
    y_scale = max((abs(val) for val in y_centered), default=0.0)
    if y_scale == 0.0:
        raise ValueError("残差方差为 0，ANCOVA 推断统计无定义")
    y_unit = [val / y_scale for val in post_shifted]
    y_cent_unit = [val / y_scale for val in y_centered]
    sst_unit = math.fsum(val * val for val in y_cent_unit)

    qty_unit = [math.fsum(q_cols[j][row] * y_unit[row] for row in range(n)) for j in range(k)]
    beta_s_unit = [0.0] * k
    for i in range(k - 1, -1, -1):
        rhs = qty_unit[i] - math.fsum(r_mat[i][j] * beta_s_unit[j] for j in range(i + 1, k))
        beta_s_unit[i] = rhs / r_mat[i][i]

    resid_unit = [
        y_unit[row] - math.fsum(scaled_cols[j][row] * beta_s_unit[j] for j in range(k))
        for row in range(n)
    ]
    sse_unit = math.fsum(e * e for e in resid_unit)
    if not math.isfinite(sse_unit) or sse_unit <= 1e-26 * sst_unit:
        raise ValueError("残差方差为 0，ANCOVA 推断统计无定义")

    # 还原系数
    beta = [(beta_s_unit[j] * y_scale) / col_scales[j] for j in range(k)]
    slope = beta[1]
    group_effect = beta[2]

    # 求 R_s^{-1} 第 2 行（对应 group_ind 系数）
    r_inv_row2 = [0.0] * k
    for col_idx in range(2, k):
        # 解 R_s @ x = e_{col_idx} 的第 2..col_idx 分量
        sol = [0.0] * (col_idx + 1)
        sol[col_idx] = 1.0 / r_mat[col_idx][col_idx]
        for i in range(col_idx - 1, 1, -1):
            rhs = -math.fsum(r_mat[i][m] * sol[m] for m in range(i + 1, col_idx + 1))
            sol[i] = rhs / r_mat[i][i]
        r_inv_row2[col_idx] = sol[2]

    r_inv_norm = math.hypot(*(r_inv_row2[m] for m in range(2, k)))
    mse_unit = sse_unit / df_res
    residual_sd = math.sqrt(mse_unit) * y_scale
    se_group = (math.sqrt(mse_unit) * r_inv_norm * y_scale) / col_scales[2]
    if not math.isfinite(se_group) or se_group <= 0.0:
        raise ValueError("分组效应标准误无定义或超出有限浮点范围")

    t_stat = group_effect / se_group
    p_value = t_two_sided_p(t_stat, df_res)
    t_crit = t_ppf(1.0 - (1.0 - conf) / 2.0, df_res)
    ci_low_effect = group_effect - t_crit * se_group
    ci_high_effect = group_effect + t_crit * se_group

    d = group_effect / pre_sd
    if group_effect != 0.0 and d == 0.0:
        raise ValueError("ANCOVA 非零效应量下溢为零，超出有限浮点范围")
    ci_low_d = ci_low_effect / pre_sd
    ci_high_d = ci_high_effect / pre_sd

    adj0 = outcome_origin + y_mean_shift - (n_treat / n) * group_effect
    adj1 = outcome_origin + y_mean_shift + (n_ctrl / n) * group_effect

    values_to_check = (
        d, ci_low_d, ci_high_d, group_effect, se_group,
        ci_low_effect, ci_high_effect, t_stat, p_value,
        slope, pre_sd, residual_sd, adj0, adj1,
    )
    if not all(math.isfinite(val) for val in values_to_check):
        raise ValueError("ANCOVA 中间计算超出有限浮点范围")

    return {
        "d": d,
        "ci_low_d": ci_low_d,
        "ci_high_d": ci_high_d,
        "group_effect": group_effect,
        "se_group_effect": se_group,
        "ci_low_effect": ci_low_effect,
        "ci_high_effect": ci_high_effect,
        "t_stat": t_stat,
        "p_value": p_value,
        "df": int(df_res),
        "n": int(n),
        "k": int(k),
        "slope": slope,
        "pooled_pre_sd": pre_sd,
        "residual_sd": residual_sd,
        "adjusted_group_means": f"{adj0:.4f}/{adj1:.4f}",
        "confidence": conf,
    }


def holm_bonferroni(
    p_values: Sequence[float],
    *,
    alpha: float = 0.05,
) -> dict[str, Any]:
    """Holm-Bonferroni 逐步向下多重比较校正。"""
    alpha_val = _validate_real_scalar(alpha, "alpha")
    if not (0.0 < alpha_val < 1.0):
        raise ValueError("alpha 必须在 (0, 1) 开区间内")
    if not isinstance(p_values, Sequence) or isinstance(p_values, (str, bytes, bytearray)):
        raise ValueError("p_values 必须为非空数值序列")
    m = len(p_values)
    if m < 1:
        raise ValueError("p_values 至少需要 1 个 p 值")

    raw: list[float] = []
    for p_val in p_values:
        num = _validate_real_scalar(p_val, "p_value")
        if not (0.0 <= num <= 1.0):
            raise ValueError("p 值必须位于 [0, 1] 区间内")
        raw.append(num)

    indexed = sorted(enumerate(raw), key=lambda pair: pair[1])
    adjusted = [0.0] * m
    running_max = 0.0
    for rank, (orig_idx, p_val) in enumerate(indexed):
        candidate = min(1.0, (m - rank) * p_val)
        running_max = max(running_max, candidate)
        adjusted[orig_idx] = running_max

    rejected = [adj_p < alpha_val for adj_p in adjusted]
    return {
        "raw_p_values": raw,
        "adjusted_p_values": adjusted,
        "rejected": rejected,
        "alpha": alpha_val,
        "m": m,
    }


holm_adjust = holm_bonferroni
holm_correct = holm_bonferroni


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


class _InputError(ValueError):
    """CLI 输入错误；消息只能使用静态说明，不拼接路径、列名或单元格。"""


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse 的原始消息可能含用户参数，不能直接写入研究日志。
        self.exit(2, "错误：命令行参数无效；请使用 --help 查看用法。\n")


def _read_csv(path: str, columns: Sequence[str]) -> list[dict[str, str]]:
    try:
        with Path(path).open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle, strict=True)
            header = next(reader, [])
            if (not header or any(not name or name != name.strip() for name in header)
                    or len(set(header)) != len(header)):
                raise _InputError("CSV 表头须非空、唯一且无首尾空白")
            if any(column not in header for column in columns):
                raise _InputError("CSV 缺少所选列；请核对表头与列选项")
            rows = []
            for row in reader:
                if len(row) != len(header):
                    raise _InputError("CSV 含空记录或行宽与表头不一致；不静默删行")
                rows.append(dict(zip(header, row)))
            if not rows:
                raise _InputError("CSV 至少需要一行数据")
            return rows
    except _InputError:
        raise
    except (OSError, UnicodeError, csv.Error, ValueError):
        raise _InputError("无法读取 CSV；请检查文件访问、UTF-8 编码及 CSV 格式") from None


def _floats(rows: list[dict[str, str]], columns: Sequence[str]) -> list[list[float]]:
    matrix = []
    for row in rows:
        try:
            converted = [float(row[column]) for column in columns]
        except (ValueError, OverflowError):
            raise _InputError("所选测量列必须包含完整有限数值") from None
        if not all(math.isfinite(value) for value in converted):
            raise _InputError("所选测量列必须包含完整有限数值")
        matrix.append(converted)
    return matrix


def _groups(rows: list[dict[str, str]], column: str) -> list[int]:
    labels = []
    for row in rows:
        text = row[column].strip()
        if re.fullmatch(r"[+-]?[0-9]+", text) is None:
            raise _InputError("分组列必须为有符号 ASCII 十进制整数标签")
        try:
            # 不经过 float，避免相邻大整数标签被舍入成同一组。
            labels.append(int(text))
        except ValueError:
            raise _InputError("分组整数标签超出当前运行时可解析范围") from None
    return labels


def _measurement_columns(option: str | None) -> list[str]:
    columns = [name.strip() for name in (option or "").split(",")]
    if len(columns) < 2 or not all(columns) or len(set(columns)) != len(columns):
        raise _InputError("测量列须至少两列，以逗号分隔，且无空列名或重复列")
    return columns


def _optional_columns(option: str | None) -> list[str]:
    if option is None:
        return []
    columns = [name.strip() for name in option.split(",")]
    if not columns or not all(columns) or len(set(columns)) != len(columns):
        raise _InputError("可选协变量或分层列不允许空列名或重复列")
    return columns


def _parse_unit_interval(option: str | None, default: float, label: str) -> float:
    if option is None:
        return default
    try:
        val = float(option.strip())
    except (ValueError, OverflowError):
        raise _InputError(f"{label} 参数须为 (0, 1) 区间内的有限浮点数") from None
    if not math.isfinite(val) or not (0.0 < val < 1.0):
        raise _InputError(f"{label} 参数须为 (0, 1) 区间内的有限浮点数")
    return val


def _parse_p_value_list(option: str | None) -> list[float]:
    if option is None or not option.strip():
        raise _InputError("需要通过 --p-values 提供至少一个以逗号分隔的 p 值")
    parts = [part.strip() for part in option.split(",")]
    if not parts or any(not part for part in parts):
        raise _InputError("p 值列表不能包含空项")
    parsed: list[float] = []
    for part in parts:
        try:
            val = float(part)
        except (ValueError, OverflowError):
            raise _InputError("p 值必须为 [0, 1] 区间内的有限浮点数") from None
        if not math.isfinite(val) or not (0.0 <= val <= 1.0):
            raise _InputError("p 值必须为 [0, 1] 区间内的有限浮点数")
        parsed.append(val)
    return parsed


def _self_test() -> int:
    # α：完全一致的条目 α=1；构造一个已知答案的小样本
    perfect = [[3.0, 3.0, 3.0], [4.0, 4.0, 4.0], [5.0, 5.0, 5.0]]
    assert abs(cronbach_alpha(perfect) - 1.0) < 1e-9
    alpha_ci_perf = cronbach_alpha_ci(perfect)
    assert alpha_ci_perf["ci_low"] == 1.0 and alpha_ci_perf["ci_high"] == 1.0

    mixed = [[1.0, 2.0, 3.0], [2.0, 3.0, 4.0], [3.0, 4.0, 5.0], [4.0, 5.0, 6.0]]
    assert 0.0 <= cronbach_alpha(mixed) <= 1.0
    realistic = [[1.0, 2.0, 1.5], [2.0, 2.5, 3.0], [4.0, 3.5, 4.5], [5.0, 5.5, 5.0]]
    alpha_ci_real = cronbach_alpha_ci(realistic)
    assert alpha_ci_real["ci_low"] < alpha_ci_real["alpha"] < alpha_ci_real["ci_high"]

    # ICC：两个评分者完全一致 → 1
    identical = [[1.0, 1.0], [2.0, 2.0], [3.0, 3.0]]
    result = icc_a1(identical)
    assert abs(result["icc_a1"] - 1.0) < 1e-9, result
    icc_ci_perf = icc_a1_ci(identical)
    assert icc_ci_perf["ci_low"] == 1.0 and icc_ci_perf["ci_high"] == 1.0
    icc_noisy = [[1.0, 1.2], [2.0, 2.5], [3.1, 2.9], [4.2, 4.0], [5.0, 4.7]]
    icc_ci_noisy = icc_a1_ci(icc_noisy)
    assert icc_ci_noisy["ci_low"] < icc_ci_noisy["icc_a1"] < icc_ci_noisy["ci_high"]

    # 效应量：两组前后测完全平行 → d ≈ 0（组效应为 0）
    pre = [1.0, 2.0, 3.0, 4.0]
    post = [2.0, 3.0, 4.0, 5.0]
    group = [0, 0, 1, 1]
    effect = anova_effect_size(pre, post, group)
    assert abs(effect["d"]) < 1e-9, effect
    assert abs(effect["group_effect"]) < 1e-9, effect

    # 效应量：两组平行但整体平移 2 → 调整后组间差仍为 0
    shifted = [4.0, 5.0, 6.0, 7.0]
    assert abs(anova_effect_size(pre, shifted, group)["d"]) < 1e-9

    # 效应量：对照组原地踏步、实验组提升 2 → 组效应 +2，d > 0
    pre2 = [1.0, 2.0, 3.0, 4.0]
    post2 = [1.0, 2.0, 5.0, 6.0]
    lifted = anova_effect_size(pre2, post2, group)
    assert abs(lifted["group_effect"] - 2.0) < 1e-9, lifted
    assert lifted["d"] > 0, lifted

    # 完整 ANCOVA 推断与特殊函数自检
    assert abs(t_two_sided_p(1.0, 1.0) - 0.5) < 1e-12
    assert abs(f_cdf(1.0, 2.0, 2.0) - 0.5) < 1e-12
    anc_full = ancova_analysis(
        [1.0, 2.0, 4.0, 2.0, 3.0, 5.0],
        [5.2, 6.8, 11.1, 10.1, 11.9, 16.0],
        [0, 0, 0, 1, 1, 1],
    )
    assert anc_full["p_value"] < 0.05 and anc_full["ci_low_d"] > 0.0

    # Holm-Bonferroni 校正
    holm = holm_bonferroni([0.005, 0.02, 0.04, 0.50])
    assert holm["adjusted_p_values"] == [0.02, 0.06, 0.08, 0.50]
    assert holm["rejected"] == [True, False, False, False]

    stats = coverage_and_abstention(
        bound=11, observed=9, required=6, required_observed=6, rejected=1, sampled=22,
    )
    assert abs(stats["coverage_ratio"] - 9 / 11) < 1e-12
    assert stats["required_coverage_ratio"] == 1.0
    assert abs(stats["rejection_rate"] - 1 / 22) < 1e-12

    print("research/metrics.py 自检通过：α(+CI) / ICC(A,1)(+CI) / ANCOVA(p,d,CI) / Holm / 覆盖率与拒收率")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _ArgumentParser(
        prog="metrics.py", description="研究指标计算工具（纯标准库，无数据文件）", allow_abbrev=False,
    )
    parser.add_argument(
        "command",
        nargs="?",
        choices=("alpha", "icc", "ancova", "alpha-ci", "icc-ci", "ancova-full", "holm"),
    )
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--csv")
    parser.add_argument("--items")
    parser.add_argument("--target", help="仅 ICC 的历史兼容标签，不选列或筛行")
    parser.add_argument("--raters")
    parser.add_argument("--pre")
    parser.add_argument("--post")
    parser.add_argument("--group")
    parser.add_argument("--covariates")
    parser.add_argument("--strata")
    parser.add_argument("--confidence")
    parser.add_argument("--p-values")
    parser.add_argument("--alpha")
    args = parser.parse_args(argv)

    options = (
        "items", "target", "raters", "pre", "post", "group",
        "covariates", "strata", "confidence", "p_values", "alpha",
    )
    has_options = any(getattr(args, name) is not None for name in ("csv", *options))
    if args.self_test or args.command is None:
        if args.command is not None or has_options:
            parser.error("自检不能与分析命令或选项混用")
        return _self_test()

    try:
        allowed_map = {
            "alpha": {"items"},
            "alpha-ci": {"items", "confidence"},
            "icc": {"raters", "target"},
            "icc-ci": {"raters", "target", "confidence"},
            "ancova": {"pre", "post", "group"},
            "ancova-full": {"pre", "post", "group", "covariates", "strata", "confidence"},
            "holm": {"p_values", "alpha"},
        }
        allowed = allowed_map[args.command]
        if any(getattr(args, name) is not None for name in options if name not in allowed):
            raise _InputError("存在不适用于当前分析命令的选项；请使用 --help")

        if args.command == "holm":
            if args.csv is not None:
                raise _InputError("存在不适用于当前分析命令的选项；请使用 --help")
            p_vals = _parse_p_value_list(args.p_values)
            alpha_val = _parse_unit_interval(args.alpha, 0.05, "alpha")
            res = holm_bonferroni(p_vals, alpha=alpha_val)
            output = json.dumps(res, ensure_ascii=False, allow_nan=False)
        else:
            if not args.csv or not args.csv.strip():
                raise _InputError("需要 --csv 指定已去标识的测量表")
            if args.command in ("ancova", "ancova-full"):
                base_cols = [(getattr(args, name) or "").strip() for name in ("pre", "post", "group")]
                if not all(base_cols) or len(set(base_cols)) != 3:
                    raise _InputError("ANCOVA 需要互不相同且非空的前测、后测和分组列")
                cov_cols = _optional_columns(args.covariates) if args.command == "ancova-full" else []
                strata_cols = _optional_columns(args.strata) if args.command == "ancova-full" else []
                all_cols = base_cols + cov_cols + strata_cols
                if len(set(all_cols)) != len(all_cols):
                    raise _InputError("ANCOVA 协变量与分层列不能与主列重复")
                columns = all_cols
            else:
                columns = _measurement_columns(
                    args.items if args.command in ("alpha", "alpha-ci") else args.raters
                )
            rows = _read_csv(args.csv, columns)

            if args.command == "alpha":
                matrix = _floats(rows, columns)
                value = cronbach_alpha(matrix)
                if not math.isfinite(value):
                    raise ValueError("非有限计算结果")
                output = f"alpha={value:.4f} k={len(columns)} n={len(matrix)}"
            elif args.command == "alpha-ci":
                conf = _parse_unit_interval(args.confidence, 0.95, "confidence")
                res = cronbach_alpha_ci(_floats(rows, columns), confidence=conf)
                output = (
                    f"alpha={res['alpha']:.4f} ci_low={res['ci_low']:.4f} "
                    f"ci_high={res['ci_high']:.4f} k={int(res['k'])} n={int(res['n'])}"
                )
            elif args.command == "icc":
                result = icc_a1(_floats(rows, columns))
                if not all(math.isfinite(value) for value in result.values()):
                    raise ValueError("非有限计算结果")
                output = f"icc_a1={result['icc_a1']:.4f} n={int(result['n'])} k={int(result['k'])}"
            elif args.command == "icc-ci":
                conf = _parse_unit_interval(args.confidence, 0.95, "confidence")
                res = icc_a1_ci(_floats(rows, columns), confidence=conf)
                output = (
                    f"icc_a1={res['icc_a1']:.4f} ci_low={res['ci_low']:.4f} "
                    f"ci_high={res['ci_high']:.4f} n={int(res['n'])} k={int(res['k'])}"
                )
            elif args.command == "ancova":
                matrix = _floats(rows, columns[:2])
                result = anova_effect_size(
                    [row[0] for row in matrix], [row[1] for row in matrix], _groups(rows, columns[2]),
                )
                output = f"d={result['d']:.4f} pooled_pre_sd={result['pooled_pre_sd']:.4f}"
            else:
                conf = _parse_unit_interval(args.confidence, 0.95, "confidence")
                matrix = _floats(rows, columns[:2])
                cov_data = None
                if cov_cols:
                    cov_mat = _floats(rows, cov_cols)
                    cov_data = [[row[j] for row in cov_mat] for j in range(len(cov_cols))]
                strata_data = None
                if strata_cols:
                    strata_data = [[row[col].strip() for row in rows] for col in strata_cols]
                res = ancova_analysis(
                    [row[0] for row in matrix],
                    [row[1] for row in matrix],
                    _groups(rows, columns[2]),
                    covariates=cov_data,
                    strata=strata_data,
                    confidence=conf,
                )
                output = (
                    f"d={res['d']:.4f} ci_low_d={res['ci_low_d']:.4f} ci_high_d={res['ci_high_d']:.4f} "
                    f"p={res['p_value']:.6g} t={res['t_stat']:.4f} df={int(res['df'])}"
                )
    except _InputError as error:
        print(f"错误：{error}", file=sys.stderr)
        return 2
    except (ValueError, OverflowError, ZeroDivisionError):
        print("错误：统计量无定义或计算超出有限浮点范围；请核对完整输入与分析设计。", file=sys.stderr)
        return 2

    # 所有校验及计算成功后才写 stdout，失败时不留下部分统计结果。
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
