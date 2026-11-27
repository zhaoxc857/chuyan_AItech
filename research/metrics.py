"""研究指标定义与统计桩（仅标准库，无数据文件）。

对应 docs/delivery-and-study.md §4.1（内容效度/可靠性/AI 对人一致性）与 §4.2
（四周前后测主研究）。本模块**只做计算与口径定义**：

- 不读取平台数据库、不读取任何作答/报告原文；
- 输入是「已去标识的测量表」（CSV：一行一个受试者 × 测量点）；
- 所有函数都可被独立复算（预注册分析脚本的可执行部分）。

为什么自己实现而不用 scipy：研究环境未必装得齐科学计算栈，而这里需要的四个量
（α、ICC(A,1)、ANCOVA 效应量、覆盖率/弃权率）都能用标准库在几十行内写清，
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
import math
import re
import sys
from numbers import Integral, Real
from pathlib import Path
from typing import Iterable, Sequence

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
    matrix = _measurement_matrix(matrix)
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
    targets = _measurement_matrix(targets)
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


def _self_test() -> int:
    # α：完全一致的条目 α=1；构造一个已知答案的小样本
    perfect = [[3.0, 3.0, 3.0], [4.0, 4.0, 4.0], [5.0, 5.0, 5.0]]
    assert abs(cronbach_alpha(perfect) - 1.0) < 1e-9
    mixed = [[1.0, 2.0, 3.0], [2.0, 3.0, 4.0], [3.0, 4.0, 5.0], [4.0, 5.0, 6.0]]
    assert 0.0 <= cronbach_alpha(mixed) <= 1.0

    # ICC：两个评分者完全一致 → 1
    identical = [[1.0, 1.0], [2.0, 2.0], [3.0, 3.0]]
    result = icc_a1(identical)
    assert abs(result["icc_a1"] - 1.0) < 1e-9, result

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

    stats = coverage_and_abstention(
        bound=11, observed=9, required=6, required_observed=6, rejected=1, sampled=22,
    )
    assert abs(stats["coverage_ratio"] - 9 / 11) < 1e-12
    assert stats["required_coverage_ratio"] == 1.0
    assert abs(stats["rejection_rate"] - 1 / 22) < 1e-12

    print("research/metrics.py 自检通过：α / ICC(A,1) / 简化 ANCOVA d / 覆盖率与拒收率；仅验证内嵌算式")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _ArgumentParser(
        prog="metrics.py", description="研究指标计算桩（无数据文件）", allow_abbrev=False,
    )
    parser.add_argument("command", nargs="?", choices=("alpha", "icc", "ancova"))
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--csv")
    parser.add_argument("--items")
    parser.add_argument("--target", help="仅 ICC 的历史兼容标签，不选列或筛行")
    parser.add_argument("--raters")
    parser.add_argument("--pre")
    parser.add_argument("--post")
    parser.add_argument("--group")
    args = parser.parse_args(argv)

    options = ("items", "target", "raters", "pre", "post", "group")
    has_options = any(getattr(args, name) is not None for name in ("csv", *options))
    if args.self_test or args.command is None:
        if args.command is not None or has_options:
            parser.error("自检不能与分析命令或选项混用")
        return _self_test()

    try:
        if not args.csv or not args.csv.strip():
            raise _InputError("需要 --csv 指定已去标识的测量表")
        allowed = {"alpha": {"items"}, "icc": {"raters", "target"},
                   "ancova": {"pre", "post", "group"}}[args.command]
        if any(getattr(args, name) is not None for name in options if name not in allowed):
            raise _InputError("存在不适用于当前分析命令的选项；请使用 --help")
        if args.command == "ancova":
            columns = [(getattr(args, name) or "").strip() for name in ("pre", "post", "group")]
            if not all(columns) or len(set(columns)) != 3:
                raise _InputError("ANCOVA 需要互不相同且非空的前测、后测和分组列")
        else:
            columns = _measurement_columns(args.items if args.command == "alpha" else args.raters)
        rows = _read_csv(args.csv, columns)

        if args.command == "alpha":
            matrix = _floats(rows, columns)
            value = cronbach_alpha(matrix)
            if not math.isfinite(value):
                raise ValueError("非有限计算结果")
            output = f"alpha={value:.4f} k={len(columns)} n={len(matrix)}"
        elif args.command == "icc":
            result = icc_a1(_floats(rows, columns))
            if not all(math.isfinite(value) for value in result.values()):
                raise ValueError("非有限计算结果")
            output = f"icc_a1={result['icc_a1']:.4f} n={int(result['n'])} k={int(result['k'])}"
        else:
            matrix = _floats(rows, columns[:2])
            result = anova_effect_size(
                [row[0] for row in matrix], [row[1] for row in matrix], _groups(rows, columns[2]),
            )
            output = f"d={result['d']:.4f} pooled_pre_sd={result['pooled_pre_sd']:.4f}"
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
