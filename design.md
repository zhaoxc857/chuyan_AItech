# 设计规范 · design.md

**项目**：AI 职业情境模拟与能力诊断平台（Tauri 2 桌面应用）
**状态**：v1.0 · 已定稿，可作为实施与验收基准
**设计方向**：墨与纸（Ink & Paper）
**上位文档**：[.local/design-foundation.md](.local/design-foundation.md)（设计推导全过程与 WCAG 130 对实算记录；本地工作区，不随版本库分发）
**本文用途**：t4 落地 Tailwind 主题与组件样式的**直接输入**；t11 设计验收的**唯一基准**。本文所有数值与上位文档完全一致，若两者冲突，以本文为准并同步修订上位文档。

---

## 0. 设计方向与硬性原则

### 0.1 一句话方向

产品最核心的资产是**能追溯到作答原文的证据**。因此把界面当作**一份被批注过的文档**来设计，而不是一个仪表盘。

- **纸** = 低饱和冷白画布，层级靠 1px 描边 + 极淡阴影建立，不用重投影、不用玻璃拟态
- **墨** = 近黑墨色文字 + 深靛蓝主色，专业、可长时间阅读不刺眼
- **荧光笔** = 全站唯一暖色（赭石黄），只出现在证据上，让证据自己跳出来
- **青瓷** = 只属于成长 / 进度 / 已观察，与主色同属冷色系但色相分离，永不与主色按钮混淆

**主色 `#2C4E92`（浅色）/ `#7FA0E8`（深色）—— 砚蓝。** 深而低饱和的靛蓝避免通用 SaaS 亮蓝的轻浮感，传达机构级工具的可信与冷静。

### 0.2 六条硬性原则（违反即视为不符合本规范）

1. **不用红 / 黄 / 绿表达能力等级或分数高低。** 产品明确"不以分数进行课程淘汰、用工筛选或人员排名"，红绿灯配色会把自诊断读成评判。维度等级改用 `primary` 的 1–5 实心 / 空心圆点 + 等宽数字 + 文字状态。
2. **"未观察到"绝不渲染为 0 分。** 证据不足是独立的第三种状态，用 `not_observed` / `not_applicable` 文字与中性色表达。
3. **不单一依赖颜色传达任何信息。** 每一条状态信息至少有两个非颜色通道（见 §6.4）。
4. **不引入第五个色相。** 全站色相仅：靛蓝（主）、青瓷（辅）、赭石（证据）、朱砂（危险）、琥珀（警告）、墨绿（成功）、信息蓝；图表专用的橙与紫只存在于 `chart-3` / `chart-4`。
5. **不用渐变色**做按钮、导航或卡片底（渐变只允许出现在品牌标志内）。
6. **所有文字对比度 ≥4.5:1，所有 UI 边界与图形对象 ≥3:1。** 取值见 §1，实算记录见上位文档 §7。

---

## 1. 配色

> 所有色值均通过 WCAG 2.1 相对亮度公式实算验证：浅色主题 65 对、深色主题 65 对，共 **130 对全部达标，0 失败**（正文 ≥4.5:1，UI ≥3:1）。完整记录见上位文档 §7。

### 1.1 主色 · 砚蓝

| 令牌 | 浅色 | 深色 | 用途 |
| --- | --- | --- | --- |
| `primary` | `#2C4E92` | `#7FA0E8` | 主按钮底、链接、激活导航底纹指示条、焦点环、步骤器当前态描边 |
| `primary-hover` | `#35589E` | `#93B0EE` | 主按钮 / 次级按钮悬停 |
| `primary-active` | `#22406F` | `#6B8FDF` | 按下态 |
| `primary-tint` | `#E8EEF9` | `#1B2946` | 激活导航底、ghost 按钮悬停底、选中卡片底、步骤器当前态底 |
| `primary-tint-strong` | `#D8E3F6` | `#243459` | ghost 按钮按下底 |
| `primary-on-tint` | `#1E3A6E` | `#C3D3F5` | tint 底上的文字与图标 |
| `on-primary` | `#FFFFFF` | `#0E1420` | 主按钮文字 |

### 1.2 辅助色 · 青瓷

| 令牌 | 浅色 | 深色 | 用途 |
| --- | --- | --- | --- |
| `accent` | `#0B6E6D` | `#4FB3B1` | 成长曲线、进度条、「已观察」徽标点、次级强调图标 |
| `accent-hover` | `#0C7C7B` | `#63C2C0` | 悬停 |
| `accent-active` | `#08595A` | `#3B9C9A` | 按下 |
| `accent-tint` | `#E2F1F0` | `#10302F` | 青瓷徽标底、进度条槽 |
| `accent-on-tint` | `#075857` | `#A5DCDA` | tint 上的文字 |
| `on-accent` | `#FFFFFF` | `#06181A` | 青瓷实底按钮文字 |

### 1.3 背景四级

| 令牌 | 浅色 | 深色 | 用途 |
| --- | --- | --- | --- |
| `canvas` | `#EDF0F6` | `#0E1420` | 应用底、页头底、ghost 悬停底、表格行悬停底 |
| `surface` | `#FFFFFF` | `#161E2C` | 卡片、面板、表格、输入框、图表容器、对话框内子块 |
| `sunken` | `#E3E9F2` | `#0A1018` | 表头、角色回复块、骨架、只读字段、禁用底、徽标 neutral 底 |
| `raised` | `#FFFFFF` | `#1C2637` | 对话框、下拉菜单、气泡、toast、skip-link |
| `scrim` | `rgba(19,26,38,.44)` | `rgba(4,7,12,.62)` | 模态遮罩 |

> **刻意设计**：浅色主题 `surface` 与 `canvas` 只差 **1.14:1**。纸的层级由 1px 描边 + 一层极淡阴影建立，不靠背景反差——强反差会让练习页嘈杂，违背"冷静聚焦"。实施时**不要**为了让卡片"更明显"而加深 canvas。

### 1.4 文字三级与禁用态

| 令牌 | 浅色 | 深色 | 用途 | 对比度结论 |
| --- | --- | --- | --- | --- |
| `text-primary` | `#131A26` | `#E8EDF5` | 正文、标题、学生作答原文、证据引文 | 对 surface 17.45:1（浅）/ 14.22:1（深） |
| `text-secondary` | `#4B586D` | `#A8B6CB` | 副标题、说明、表格次要列、角色回复 | 对 surface 7.20:1 / 8.13:1 |
| `text-tertiary` | `#606876` | `#7E8DA3` | 元信息、时间戳、ID、占位符、空态图标、页脚 | 对 surface 5.62:1 / 4.96:1；**对 sunken 4.60:1 / 5.66:1**（最弱一档仍达标） |
| `disabled-text` | `#606876` | `#7E8DA3` | 禁用控件文字（与 tertiary 同值） | 对 disabled-bg 4.60:1 / 5.66:1 |
| `disabled-bg` | `#E3E9F2` | `#0A1018` | 禁用控件底（直接复用 sunken） | — |

### 1.5 边框两级

| 令牌 | 浅色 | 深色 | 用途 | 对比度结论 |
| --- | --- | --- | --- | --- |
| `border-subtle` | `#DCE2EC` | `#273245` | 卡片描边、分隔线、表格行线、rail 右边线（**纯装饰**） | 1.30:1，装饰性分隔不受 WCAG 1.4.11 约束 |
| `border-strong` | `#68748A` | `#61748F` | **输入框 / 下拉 / 复选框等控件边界**、表格外框、步骤器未开始态 | 对 surface 4.72:1 / 3.51:1；对 canvas 4.13:1 / 3.86:1；对 sunken 3.86:1 / 4.00:1，均 ≥3:1 |

> **`border-strong` 取 `#68748A` 这个比"好看"更灰的值是有意的**：输入框描边必须 ≥3:1（WCAG 1.4.11 要求控件边界可识别）。实施时**不得**为了美观调浅。

### 1.6 语义色（含 tint 与 on-tint）

| 语义 | 实色（浅 / 深） | tint（浅 / 深） | on-tint（浅 / 深） | 用途 |
| --- | --- | --- | --- | --- |
| 成功 `success` | `#17714A` / `#4FBF8B` | `#E3F3EA` / `#10291F` | `#0F5334` / `#9BDCB9` | 保存成功、服务已连接、报告就绪 |
| 警告 `warning` | `#8A5A00` / `#E0A94A` | `#FBF0DC` / `#2B2210` | `#6B4600` / `#F0CE93` | 码点接近上限、固定话术降级、覆盖不足 |
| 危险 `danger` | `#B3261E` / `#F0837C` | `#FBE9E7` / `#2E1715` | `#8C1D18` / `#F6B3AC` | 校验失败、评分失败、删除确认、服务不可用 |
| 信息 `info` | `#1F5FA8` / `#7FB2EE` | `#E6F0FA` / `#152438` | `#17497E` / `#B9D4F7` | 提示条、访客模式说明、模式设置 |
| `danger-hover` | `#C42B22` / `#F4978F` | — | — | danger 按钮悬停 |
| `danger-active` | `#93201A` / `#D96A63` | — | — | danger 按钮按下 |

tint 只做底，文字一律用 on-tint，全部 ≥4.5:1（最低 5.93:1 浅 / 7.29:1 深）。

### 1.7 证据高亮 · 暖赭（全站唯一暖色）

| 令牌 | 浅色 | 深色 | 用途 |
| --- | --- | --- | --- |
| `evidence-bg` | `#FDF3D7` | `#3A2E12` | 行内证据标记底、证据引文块底 |
| `evidence-text` | `#5A4108` | `#F2D9A0` | 被标注的原文文字色 |
| `evidence-mark` | `#A87C21` | `#A07930` | 行内标记**下划线**色、引文块**左侧 3px 条**色 |
| `evidence-tag-bg` | `#5A4108` | `#F2D9A0` | 「证据」pill 底（反相，深底白字） |
| `evidence-tag-text` | `#FFFFFF` | `#221A08` | 「证据」pill 文字 |

**四通道（硬性要求，缺一不可）**：

| 通道 | 行内标记 `<mark>` | 引文块 |
| --- | --- | --- |
| ① 背景 | `evidence-bg` | `evidence-bg` |
| ② 文字色 | `evidence-text` | `evidence-text` |
| ③ 描边 / 下划线 | `evidence-mark` **2px 实线下划线** | `evidence-mark` **左侧 3px 实色条** |
| ④ 文字标签 | 后紧接「证据」pill（`text-micro`/500，`evidence-tag-bg` 底） | 块标题「证据」+ `utteranceId` 等宽 |

对比度：`evidence-text` / `evidence-bg` = 8.65:1（浅）/ 9.63:1（深）；`evidence-mark` / `evidence-bg` = 3.41:1 / 3.34:1，≥3:1。

### 1.8 焦点色与图表色

| 令牌 | 浅色 | 深色 | 用途 |
| --- | --- | --- | --- |
| `focus` | `#2C4E92` | `#8FB0F0` | 焦点环（复用主色，不引入第二种高亮色） |
| `chart-1` | `#2C4E92` | `#7FA0E8` | 主序列（本次报告 / 雷达主体） |
| `chart-2` | `#0B6E6D` | `#4FB3B1` | 次序列（基线 / 对比组） |
| `chart-3` | `#B0531F` | `#E39A5F` | 第三序列（不可比分组，需图例注明） |
| `chart-4` | `#6A4C93` | `#B39DDB` | 第四序列 |
| `chart-grid` | `#E3E9F2` | `#273245` | 网格线 |
| `chart-axis-text` | `#4B586D` | `#A8B6CB` | 轴标签、刻度 |

焦点环实测对 surface / canvas / sunken / primary-tint：浅 6.59–8.04:1，深 6.64–8.76:1，均 ≥3:1。
四个图表序列色对 surface 与 canvas 均 ≥3:1（最低 4.48:1）。

### 1.9 阴影

| 令牌 | 浅色 | 深色 | 用途 |
| --- | --- | --- | --- |
| `shadow-xs` | `0 1px 2px rgb(19 26 38 / .06)` | `0 1px 2px rgb(0 0 0 / .40)` | 表头下细层、对话轮次卡、内嵌块 |
| `shadow-sm` | `0 1px 3px rgb(19 26 38 / .08), 0 1px 2px rgb(19 26 38 / .04)` | `0 1px 3px rgb(0 0 0 / .45), 0 1px 2px rgb(0 0 0 / .30)` | 卡片静止态 |
| `shadow-md` | `0 4px 12px rgb(19 26 38 / .10), 0 1px 3px rgb(19 26 38 / .06)` | `0 4px 12px rgb(0 0 0 / .50), 0 1px 3px rgb(0 0 0 / .35)` | 卡片悬停、下拉、气泡、skip-link |
| `shadow-lg` | `0 16px 40px rgb(19 26 38 / .16), 0 2px 8px rgb(19 26 38 / .08)` | `0 16px 40px rgb(0 0 0 / .60), 0 2px 8px rgb(0 0 0 / .40)` | 对话框、抽屉 |

浅色用极低不透明度墨色（不用纯黑，避免发脏）；深色用更高不透明度黑——桌面应用常驻深色时阴影是唯一层级手段，必须给足。

### 1.10 主题切换

- 三态：`跟随系统` / `浅色` / `深色`，入口在账号页「模式设置」，持久化到 localStorage。
- 实现约定：`<html data-theme="light|dark">`；未设置时由 `@media (prefers-color-scheme: dark)` 决定。
- 同步声明 `color-scheme`，让滚动条与原生表单控件跟随主题。
- 切换时**不做整页过渡动画**（避免闪白），只让 `background-color` / `color` 走 120ms transition。

---

## 2. 字体

### 2.1 字体族与中文回退

```css
--font-sans: system-ui, -apple-system, "Segoe UI", Roboto,
  "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei UI", "Microsoft YaHei",
  "Noto Sans CJK SC", "Source Han Sans SC", "WenQuanYi Micro Hei", sans-serif;

--font-mono: ui-monospace, "SFMono-Regular", "Cascadia Code", "Cascadia Mono",
  "Consolas", "Liberation Mono", "Menlo", "Noto Sans Mono CJK SC", monospace;
```

中文优先，**零 Web 字体**（桌面应用不应为首屏等一个字体文件）。`system-ui` 在 Win11 映射 Segoe UI Variable、macOS 映射 San Francisco，随后显式挂中文族，保证三平台原生级中文渲染。

### 2.2 字号 / 字重 / 行高总表（元素 → 字号 → 字重 → 行高 → 用途）

| 令牌 | 字号 | 行盒 | 字重 | 用途 |
| --- | --- | --- | --- | --- |
| `text-display` | 32px | 39px（1.22） | 600 | 欢迎页主标题、空态大标题（每屏最多一次） |
| `text-h1` | 24px | 31px（1.30） | 600 | 页面标题（页头） |
| `text-h2` | 20px | 27px（1.35） | 600 | 区块标题、对话框标题、报告「结论 / 证据 / 行动」三段标题 |
| `text-h3` | 18px | 25px（1.40） | 600 | 卡片标题、小节标题、账号页分组标题、空态标题 |
| `text-body` | 15px | 25.5px（1.70） | 400 | 正文、学生作答、证据引文、按钮文字、输入文字、提示条标题（600 时） |
| `text-help` | 13px | 21px（1.60） | 400 | 表单帮助、错误提示、副标题、说明文字、表头、breadcrumb |
| `text-micro` | 12px | 18px（1.50） | 500 | 徽标、元信息、ID、时间戳、图例、步骤器标签、分组标题 |

### 2.3 字重用途

| 字重 | 用途 |
| --- | --- |
| 400 | 正文、辅助、表格数值、说明 |
| 500 | **全部 `text-micro`**、表单 label、表头、导航默认态、徽标 |
| 600 | 全部标题（display / h1 / h2 / h3）、主按钮、激活导航、步骤器当前态、提示条标题、报告综合分数值 |
| 700 | **仅两处**：品牌字标、报告综合分（0–100） |

小字号（12–13px）在 400 下会"发虚"，因此 `text-micro` 与 label 一律用 500 补偿——500 是补偿而非强调。700 用滥就失去强调作用，全文只留两个重音点。

### 2.4 等宽字体用途

**用等宽**：`utteranceId` / `segmentId` / `snapshotId` / `releaseId` / `jobId` / digest、码点区间 `[startCp, endCp)`、维度分与综合分（0–100，一位小数）、轮次序号、时间戳、HTTP 状态码与错误 `code`、服务地址 / 端口 / 路径、`roleMode` 等枚举值。配 `font-variant-numeric: tabular-nums`。

**不用等宽**：中文证据引文本身、任何成句的中文。

理由：等宽让同位数的数值竖直对齐，便于逐行比对；而中文在等宽字体下字形度量差、可读性明显下降，引文要用正文族保持"这是你说的话"的语感。

---

## 3. 间距

### 3.1 基数

**4px 基座 + 8px 主导节奏。**

选 4px 而非 8px 作基座：8px 拿不到 12 / 20 / 28 这类中间值，表单与徽标会被迫取 8 或 16 而失调。但**模块级间距全部落在 8 的倍数**（8/16/24/32/40），节奏仍然统一——4px 只服务于微调。

### 3.2 间距基数表

| 令牌 | 值 | 典型用途 |
| --- | --- | --- |
| `sp-1` | 4px | 图标与文字间距、等级圆点间距、骨架条间距 |
| `sp-2` | 8px | 徽标内左右、步骤器步骤间距、表格 caption 内边距；**表单 label→控件与控件→帮助文字不用本令牌，用 6px**（见 §3.3 与 §4.4） |
| `sp-3` | 12px | 按钮组内间距、对话框头部图标→文字、表格单元格左右（紧凑档） |
| `sp-4` | 16px | 小按钮内左右、卡片内左右（紧凑档）、提示条内左右、表格单元格左右、narrow 档页面左右、对话轮次卡内边距 |
| `sp-5` | 20px | **卡片内边距（默认）**、表单字段间距、账号页信息行间距、图表容器内边距 |
| `sp-6` | 24px | 卡片网格 gap、两栏 gap、对话框内边距、**页头下边距**、`sp-page-top` |
| `sp-7` | 32px | 页面上下内边距（wide / standard 档）、standard 档页面左右 |
| `sp-8` | 40px | **模块间距（同页一级区块之间）**、wide 档页面左右 |
| `sp-section` | 48px | 报告页「结论 → 证据 → 行动」三段之间的分隔 |

### 3.3 典型组合

| 场景 | 组合 |
| --- | --- |
| 卡片内边距 | 上下 `sp-5`、左右 `sp-5`（大卡片 / 对话框改 `sp-6`） |
| 卡间距（网格 gap） | `sp-6` |
| 页头下边距 | `sp-6`（= `sp-page-top`） |
| 表单字段间距 | `sp-5`；label→控件 6px；控件→帮助文字 6px（见 §4.4，比 `sp-2` 更紧：13px 帮助文字不需要 8px 呼吸） |
| 模块间距 | `sp-8`（同页一级区块）；报告三段之间 `sp-section` |
| 按钮组 | gap `sp-3` |
| 页头 | padding `sp-4 sp-8`；`min-height: 72px` |
| 页面左右内边距 | `sp-8`（wide）/ `sp-7`（standard）/ `sp-4`（narrow） |
| 提示条 | padding `sp-3 sp-4` |
| 徽标 | padding `2px sp-2` |
| 表格单元格 | 左右 `sp-4`，表头行高 40px、数据行高 44px |
| 对话轮次卡 | padding `sp-4`；头部行与主体 `sp-3` |
| 空态容器 | padding `48px sp-6` |

把"卡片 20px、网格 24px、模块 40px"固定下来，页面之间就不会出现各自为政的留白，翻页时视线落点一致。

---

## 4. 组件样式

### 4.1 按钮（四变体 × 两尺寸）

**公共规格**：`md` 高 40px（默认）/ `sm` 高 32px；最小宽度 `md` 88px / `sm` 64px；内边距 `0 sp-4` / `0 sp-3`；字号 `text-body` / `text-help`；字重 600；圆角 `radius-md`（8px）；`display:inline-flex; align-items:center; justify-content:center; gap: sp-2`；过渡 `background-color / border-color / color` 120ms `ease-out`。

| 变体 | 底 | 字 | 边框 | hover | active | disabled |
| --- | --- | --- | --- | --- | --- | --- |
| **primary** | `primary` | `on-primary` | 1px `primary` | 底与边框 `primary-hover` | 底与边框 `primary-active` | 底 `disabled-bg`、字 `disabled-text`、边框同底、`cursor:not-allowed` |
| **secondary** | `surface` | `primary` | 1px `border-strong` | 底 `primary-tint`、字 `primary-on-tint`、边框 `primary` | 底 `primary-tint-strong` | 同 primary |
| **ghost** | `transparent` | `primary` | 1px transparent | 底 `primary-tint`、字 `primary-on-tint` | 底 `primary-tint-strong` | 字 `disabled-text`、无底无边 |
| **danger** | `danger` | `#FFFFFF`（浅）/ `on-primary`（深） | 1px `danger` | 底与边框 `danger-hover` | 底与边框 `danger-active` | 同 primary |

**状态规则**：

| 状态 | 规则 |
| --- | --- |
| 焦点 | 全部 `outline: 2px solid focus; outline-offset: 2px` |
| loading | 文案前加 16px spinner（`currentColor`）；`aria-busy="true"`；`pointer-events:none`；**宽度锁定**避免加载时按钮宽度跳动 |
| 图标按钮 | 方形 40×40 / 32×32，无最小宽度，圆角 `radius-md`，**必须**带 `aria-label` |
| danger 使用范围 | 仅不可逆破坏（删除账号、删除会话、放弃练习），且**必须**二次确认；删除确认对话框默认焦点在「取消」 |

**分工理由**：primary 实色块承担"前进"，secondary 描边承担"并列选择"，ghost 承担低权重图标 / 文字操作，danger 单独一档从视觉上阻止误触——四档分工明确，**一个页面不会出现两个实色主按钮**。

### 4.2 卡片

| 属性 | 值 |
| --- | --- |
| 底 / 圆角 / 边框 / 阴影 / 内边距 | `surface` / `radius-lg`（12px）/ 1px `border-subtle` / `shadow-sm` / `sp-5` |
| 标题 | `text-h3`/600，`margin-bottom: sp-2` |
| 副标题 / 元信息 | `text-help` `text-secondary` |

**状态规则**：

| 状态 | 规则 |
| --- | --- |
| 可交互 hover | 边框 `border-strong` + `shadow-md` + `translateY(-1px)`，120ms |
| 可交互 active | `translateY(0)` + `shadow-sm` |
| 选中态 | 边框 1px `primary` + `shadow-md` + 左侧 3px `primary` 指示条（高 20px，`border-radius: 0 2px 2px 0`） |
| 非交互卡 | 无 hover 变化 |

### 4.3 导航栏 —— 左侧竖排导航（left rail）

**结论：左侧竖排导航。**

**选择理由（三条，按权重）**：
1. 桌面应用常驻 + 9 个页面组，左侧竖排给"我在哪里"一个不随窗口宽度变化的稳定锚点；顶部横排在中文 4–6 字标签下超过 6 项就开始折行或压缩。
2. 练习播放器需要把水平宽度全部留给作答区与证据；顶部导航会与页头、阶段步进器争夺同一行高度。
3. Tauri 自定义标题栏天然与左侧 rail 共存（rail 自带品牌区，标题栏只需留拖拽区），而顶部导航要与窗口控制按钮争位。

| 属性 | 值 |
| --- | --- |
| 宽度 | 248px（compact 档收 64px） |
| 定位 | `position: sticky; top: 0; height: 100dvh; overflow-y: auto`，不随主内容滚动 |
| 底 / 右边线 | `surface` / 1px `border-subtle` |
| 结构 | `flex column`：品牌区 → 导航组（可分组）→ `margin-top:auto` 底部槽 |
| **品牌区** | 高 56px，padding `0 sp-5`；28px 方形标志（`radius-md`、底 `primary`、白色字标首字、`text-help`/700）+ 字标（`text-body`/700 `text-primary`），间距 `sp-2`；compact 档只留标志 |
| **导航项** | 高 40px，`margin: 0 sp-3`，`radius-md`，padding `0 sp-3`，gap `sp-3`；20px 图标 + `text-body`/500 文字 |
| 默认态 | 字 `text-secondary`，图标 `text-tertiary` |
| hover | 底 `canvas`，字 `text-primary`，图标 `primary` |
| **激活态** | 底 `primary-tint`，字 `primary-on-tint`/600，图标 `primary`，**左侧 3px `primary` 指示条**（高 20px，`border-radius: 0 2px 2px 0`），`aria-current="page"` |
| 分组标题 | `text-micro`/500 `text-tertiary`，padding `0 sp-3`，`margin-top: sp-5` |
| 底部槽 | `margin-top:auto`，`border-top: 1px border-subtle`，padding `sp-4`，放账号入口 + 模式徽标 |
| compact 档 | 宽 64px，文字 `display:none`，项改 40×40 居中，用 `aria-label` + `title` 提供名称 |

激活态同时用**背景、文字色、字重、左侧指示条**四通道，色盲用户与灰度打印都能识别当前位置。

### 4.4 表单控件

| 部件 | 规格 |
| --- | --- |
| **label** | `text-help`/500 `text-secondary`，`margin-bottom: 6px`；必填项在文案后加 `*`（`danger`）+ `aria-required="true"`——**不用颜色单独表示必填** |
| **输入框 / 下拉** | 高 40px，`radius-md`，底 `surface`，边框 1px `border-strong`，padding `0 sp-3`，`text-body`，placeholder `text-tertiary` |
| **多行文本** | 最小高 96px，padding `sp-2 sp-3`，`resize: vertical`，行高 1.70 |
| **hover** | 边框加深至 `#5F6B80`（浅）/ `#6E819E`（深） |
| **focus** | 边框 `primary` + `outline: 2px solid focus; outline-offset: 2px` |
| **`aria-invalid="true"`** | 边框 `danger` + 帮助文字前置 16px `danger` 警告图标 + 文字 `danger`；`aria-describedby` 指向该帮助文字；**文字说明始终保留，不只变红** |
| **disabled** | 底 `disabled-bg`，字 `disabled-text`，边框 `border-subtle`，`cursor:not-allowed` |
| **readonly** | 底 `sunken`，边框 `border-subtle` |
| **帮助 / 错误文字** | `text-help`，`margin-top: 6px`；错误带图标 |
| **码点计数器** | `text-micro` `font-mono` `text-tertiary`，右对齐；≥90%（1350/1500）变 `warning` **并同时显示文字**「接近上限」；≥100% 显示「已达上限，需删减」 |
| **复选框 / 单选** | 18×18px，`accent-color: primary`；标签可点，命中区 ≥32px；focus-visible 加 outline |
| **开关** | 44×24px，`radius-full`；关 = 底 `border-strong`、圆点在左；开 = 底 `primary`、圆点在右（滑块 20px，`surface` 色）；`role="switch"` + `aria-checked`；**不只用颜色——开态圆点在右是位置线索** |

码点计数器在临近上限时**同时**变色和显示文字，因为色盲用户看不到颜色变化。

> **2026-11-23 · t11 验收后修订（F-06）**：复选框 input 自身命中区为 18px，低于上表「≥32px」的理想值；有效热区由相邻可点 `<label>` 补足（label 与 input 同行、gap 8px，点击文字即切换）。桌面端鼠标场景下影响很小，故保留 18px 视觉尺寸而不外包 32px 透明命中区——后者会让控件视觉重心偏移。若后续要做触屏适配，再外包 `flex size-8 items-center justify-center` 的可点包装。
>
> 同次修订（增量补记）：开关滑块颜色由「白色」改为「`surface`」。深色主题下 `surface`(#161E2C) 与 `primary`(#7FA0E8) 对比 6.44:1，比纯白更协调，且与「开态轨道 = primary」形成同源关系。

### 4.5 徽标 Badge

高 22px（micro 档 20px），`radius-full`，padding `2px sp-2`，`text-micro`/500，`display:inline-flex; align-items:center; gap: 6px`。

**结构 = tint 底 + on-tint 字 + 6px 前置实色圆点**（或 14px 图标）。圆点用语义实色而非 tint，保证 ≥3:1。

| 变体 | 底 | 字 | 点 |
| --- | --- | --- | --- |
| neutral | `sunken` | `text-secondary` | `border-strong` |
| primary | `primary-tint` | `primary-on-tint` | `primary` |
| accent | `accent-tint` | `accent-on-tint` | `accent` |
| success | `success-tint` | `success-on-tint` | `success` |
| warning | `warning-tint` | `warning-on-tint` | `warning` |
| danger | `danger-tint` | `danger-on-tint` | `danger` |
| info | `info-tint` | `info-on-tint` | `info` |

状态永远"色 + 字 + 点 / 图标"三通道——「未观察到」「不可比」「固定话术」是核心语义，不能让色盲用户靠猜。

### 4.6 提示条 Alert

`radius-md`，底语义 tint，padding `sp-3 sp-4`，`display:flex; gap: sp-3`；左侧 20px 语义实色图标 + 内容区（标题 `text-body`/600 on-tint + 正文 `text-help` on-tint）；**左侧 3px 实色条**（`border-left: 3px solid` 语义实色）增强灰度可分性；可关闭变体带 32×32 ghost 图标按钮。

- 变体：info / success / warning / danger
- `role="alert"`（危险 / 阻塞）或 `role="status"`（提示）

### 4.7 表格

| 属性 | 值 |
| --- | --- |
| 容器 | 底 `surface`，`radius-lg`，边框 1px `border-subtle`，`overflow: hidden` |
| 表头 | 底 `sunken`，高 40px，padding `0 sp-4`，`text-help`/500 `text-secondary`，`border-bottom: 1px border-subtle` |
| 数据行 | 高 44px，padding `0 sp-4`，`text-body` `text-primary`，`border-bottom: 1px border-subtle`（末行无） |
| 数值列 | 右对齐 + `font-mono` + `font-variant-numeric: tabular-nums` |
| 行 hover（可点行） | 底 `canvas` |
| `<caption>` | `text-help` `text-secondary`，`caption-side: bottom`，padding `sp-3 sp-4` |
| 空表 | 表内嵌空态（不是空白） |

维度表是报告的核对面，等宽 + tabular-nums 让 `25.0` / `75.0` / `100.0` 竖直对齐，便于逐行比对。

### 4.8 步进器 Stepper（阶段步进器）

水平排列，`display:flex; align-items:center; gap: sp-2`；步骤间连接线 2px 高、`flex:1`、色 `border-subtle`，已完成段改 `primary`。

| 状态 | 方块（24×24，`radius-md`） | 标签（`text-help`） |
| --- | --- | --- |
| 已完成 | 底 `primary`，白色 ✓ 图标 14px | `text-secondary` |
| **当前** | 底 `primary-tint`，**边框 2px `primary`**，数字 `primary-on-tint`/600 | `text-primary`/600 + `aria-current="step"` |
| 未开始 | 底 `surface`，边框 1px `border-strong`，数字 `text-tertiary` | `text-tertiary` |

- 步骤 >5 时标签改为 `title` + `aria-label`（方块保留），避免横向挤压。
- 阶段名旁可挂 `warning` 徽标表示该阶段发生 `script_fallback` 降级。
- 步骤间连接线圆角取 `radius-full`（2026-11-23 · t11 验收后修订补记：规范原未规定，`rounded-full` 与方块的 `radius-md` 形成"线是线、块是块"的区分，不与步骤方块抢形体）。

三态各用"填充 / 描边 / ✓ 图标"区分，不依赖颜色；当前态用 2px 描边而非改色，灰度与打印下仍突出；方块而非圆形，与"文档"气质一致。

### 4.9 对话轮次卡片 Turn Card

| 属性 | 值 |
| --- | --- |
| 容器 | 底 `surface`，`radius-lg`，边框 1px `border-subtle`，`shadow-xs`，padding `sp-4` |
| 头部行 | 左：neutral 徽标「第 N 轮」+ 阶段名 `text-help` `text-secondary`；右：时间 `text-micro` `font-mono` `text-tertiary` |
| 主体 | 学生作答 `text-body`/1.70 `text-primary`；**角色回复** `text-body`/1.70 `text-secondary`，底 `sunken`，`radius-md`，padding `sp-3` |
| 底部 meta | `text-micro` `font-mono` `text-tertiary`（`utteranceId`）；降级时加 `warning` 徽标「固定话术」 |
| 证据引文块 | 底 `evidence-bg`，左侧 3px `evidence-mark`，`radius-md`，padding `sp-3`，引文 `text-body` `evidence-text`，后跟「证据」pill |

角色回复用 sunken 底与学生作答区分，避免两条同权重文本混读；降级徽标兑现"不伪造模型答复"的承诺。

### 4.10 对话框 Dialog

| 属性 | 值 |
| --- | --- |
| 遮罩 | `scrim` 全屏；`backdrop-filter: blur(2px)`（reduced-motion 下去掉 blur、保留遮罩） |
| 面板 | 底 `raised`，`radius-xl`（16px），`shadow-lg`，`max-width: 480px`（**危险确认 400px**），padding `sp-6` |
| 头部 | 标题 `text-h2`/600 + 右侧 32×32 ghost 关闭按钮 |
| 正文 | `text-body` `text-secondary` |
| 操作区 | 右对齐，gap `sp-3`，主操作在最右；**危险确认默认焦点在「取消」** |
| 无障碍 | `role="dialog"` `aria-modal="true"` `aria-labelledby`；焦点陷阱；Escape 关闭；关闭后焦点返回触发元素；打开时焦点落在面板内第一个可聚焦元素 |

破坏性确认用更窄的 400px + danger 主按钮，从版式尺寸上就与普通对话框区分，减少"顺手点了确认"。

### 4.11 骨架屏 Skeleton

| 属性 | 值 |
| --- | --- |
| 元素 | 底 `sunken`，文本行高 12px / `radius: 3px`，方块 `radius-md` |
| 动画 | shimmer 1.4s `linear` `infinite`：`background-position` 从 -200% 到 200%，渐变 `sunken → canvas → sunken` |
| 容器 | `aria-busy="true"` + **可见文字「正在加载」** `text-help` `text-secondary` |
| `prefers-reduced-motion: reduce` | 去掉 shimmer，改静态 `sunken` + `opacity: .7`，文字保留 |

骨架只是装饰，加载状态必须同时有文字与 `aria-busy`——屏幕阅读器用户和关闭动画的用户都能感知"正在加载"。

### 4.12 图表容器 Chart Container

| 属性 | 值 |
| --- | --- |
| 容器 | `<figure>`，底 `surface`，`radius-lg`，边框 1px `border-subtle`，padding `sp-5`，`margin: 0` |
| 画布区 | `min-height: 320px`（雷达 360px），`role="img"` + `aria-label`（一句中文结论摘要） |
| `<figcaption>` | `text-help` `text-secondary`，`margin-top: sp-3`，`caption-side: bottom` |
| 等价表 | `<details>` 折叠，`<summary>`「查看等价数据表」；展开渲染同源表格 |
| 网格线 | 1px `chart-grid` |
| 轴文字 | `text-help` `chart-axis-text` |
| 序列 | `chart-1..4`；雷达填充 = 序列色 18% 不透明度 + 2px 序列色描边 |
| 图例 | `text-micro`，10px 色块 + 文字，置于画布上方右侧 |
| 空数据 | 画布区内嵌空态，不渲染空白框 |
| 画布外框 | `rounded-md` + 1px `border-line` + 底 `canvas`（2026-11-23 · t11 验收后修订补记） |
| 取色回退链 | 画布每次从 `--cs-chart-*` 读取；缺失时回退 `--cs-primary` / `--cs-accent` / `--cs-warning` / `--cs-info`（2026-11-23 · t11 验收后修订补记） |

产品体验底线要求"雷达图、成长图有等价文字 / 表格"，`<figure>` + `<figcaption>` + `<details>` 是最贴合语义且最省实现成本的容器。

---

## 5. 布局

### 5.1 App Shell 结构

```text
┌──────────────┬──────────────────────────────────────────┐
│  app-rail    │  page-header（面包屑 + 标题 + 副标题 + 操作区）│
│  (248px)     │──────────────────────────────────────────│
│  品牌区       │  main#main                                │
│  导航组       │   padding: 0 40px 40px                    │
│  底部槽       │   max-width: 1120px                       │
└──────────────┴──────────────────────────────────────────┘
```

```css
.app-shell { display: grid; grid-template-columns: 248px 1fr; min-height: 100dvh; }
.app-rail  { position: sticky; top: 0; height: 100dvh; overflow-y: auto; }
.app-main  { display: flex; flex-direction: column; min-width: 0; }
```

- `skip-link` 是 shell 内第一个可聚焦元素，`href="#main"`。
- 主滚动区是 `.app-main`，rail 固定不跟随滚动。
- Tauri 标题栏拖拽区（`data-tauri-drag-region`）加在 page-header 左侧标题区，高 56px。
- 建议 Tauri 窗口默认 1360×880，最小 1024×680。

### 5.2 内容最大宽度

| 令牌 | 值 | 页面 |
| --- | --- | --- |
| `content-max` | 1120px | 目录、场景详情、报告、历史、**欢迎**（默认） |
| `content-max-narrow` | 640px | 注册、登录、访客、404 |
| `content-max-wide` | 1280px | 进度（双图表） |
| `content-max-answer` | 760px | 练习页作答区（居中单栏） |

练习与报告是"读"的页面，1120px 内中文单行不超过约 45 字，减少视线横跳；表单收窄到 640px 是因为宽表单会让字段间距失控、输入框视线跳跃过大。

> **2026-11-23 · t11 验收后修订（F-01）**：欢迎页原列于 `content-max-narrow`，现移至默认行（`content-max` 1120px）。理由是欢迎页为「hero + 三入口卡片网格 + 边界说明」结构，640px 下三列每列仅约 190px，卡片标题 + 副标题 + 两三行正文 + 按钮会明显拥挤；1120px 下每列约 350px 才舒展。

### 5.3 响应式栅格

| 场景 | 规格 |
| --- | --- |
| 卡片列表（目录） | `grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: sp-6` |
| 两栏（报告 / 详情） | `grid-template-columns: minmax(0, 2fr) minmax(0, 1fr); gap: sp-6`；<1280 收单栏 |
| 三栏（账号页信息） | `repeat(auto-fit, minmax(240px, 1fr)); gap: sp-5` |
| 练习播放器 | 单栏，作答区 `content-max-answer` 居中 |

`auto-fill` + `minmax` 让目录在任意窗口宽度下都不出现"半张卡"的破版；`minmax(0, …)` 防止长 ID 把栅格撑爆。

### 5.4 页头模式

| 属性 | 值 |
| --- | --- |
| 布局 | `display:flex; align-items:flex-start; justify-content:space-between; gap: sp-6` |
| 尺寸 | `padding: sp-4 sp-8`，`min-height: 72px` |
| 分隔 | `border-bottom: 1px border-subtle`，底 `canvas`（与内容同色，只靠线分隔） |
| 左列 | 面包屑（`text-help` `text-secondary`，`/` 分隔）→ h1 `text-h1`/600 → 副标题 `text-help` `text-secondary`（`margin-top: 2px`） |
| 右列 | 操作区，`display:flex; gap: sp-3; align-items:center`，右对齐 |

页头与内容同底、只用 1px 线分隔，是"纸"的最低噪音做法；操作区放右侧符合桌面端右手热区。

### 5.5 空态与加载态版式

| 状态 | 版式 |
| --- | --- |
| **空态** | 居中容器 `max-width: 400px; padding: 48px sp-6; text-align:center`；48px 线性图标（`stroke-width: 1.5`，`text-tertiary`）→ 标题 `text-h3`/600 `text-primary` → 说明 `text-help` `text-secondary` → 主操作按钮（`margin-top: sp-5`） |
| **加载态** | 骨架屏 + 可见「正在加载」文字；整页加载用 3–5 个卡片骨架（`repeat(auto-fill, minmax(300px,1fr))`） |
| **错误态** | `danger` Alert（含 `role="alert"`）+ 重试 `secondary` 按钮；整页错误用居中容器，图标改 `danger` 48px |
| **评分等待** | 居中容器：`info` 徽标「评分中」+ 说明文字 + 进度提示；**不**用全屏遮罩 |

空态必须给下一步动作，否则学生会在目录空页失去方向；图标与标题用不同色阶（tertiary vs primary）保留层级，不用同色糊成一团。

### 5.6 响应式断点（Tauri 窗口可缩放）

| 断点 | 宽度 | rail | 内容 |
| --- | --- | --- | --- |
| **wide** | ≥1280px | 248px 完整 | `content-max` 1120 / wide 1280，两栏 2fr/1fr，页面左右 `sp-8` |
| **standard** | 1024–1279px | 248px 完整 | `content-max` 960，单栏，页面左右 `sp-7` |
| **compact** | 860–1023px | **64px 图标栏**（文字隐藏，`aria-label` + `title`） | `content-max` 960，卡片网格 `minmax(240px,1fr)` |
| **narrow** | <860px | **抽屉**：`position:fixed; transform:translateX(-100%)`，开时加遮罩 + Escape 关闭 + 关闭后焦点回菜单按钮 | `max-width:100%`，页面左右 `sp-4`，页头左侧出现 40×40 菜单按钮 |

桌面应用也会被用户拉小，compact 档把 rail 收成图标栏既保住导航又不吃掉作答区宽度；narrow 档在桌面场景罕见，所以用最省的抽屉方案而不做底部标签栏（那会把桌面应用伪装成移动应用）。

> **2026-11-23 · t11 验收后修订（增量补记）**：narrow 档抽屉的机制**条件渲染与 `translateX(-100%)` 二者等价，任选其一**。上表的 `translateX(-100%)` 是"常驻 DOM + 移出视口"方案；实现采用条件渲染（`drawerOpen` 为真才挂载），好处是未打开时抽屉天然不在 Tab 序列、无需额外 `inert`/`aria-hidden` 处理，且省掉一次合成层。二者在键盘可达性与 Escape 行为上要求一致：Escape 关闭 + 关闭后焦点回菜单按钮 + 打开时焦点移入抽屉第一项。

---

## 6. 无障碍与交互底线

### 6.1 焦点环

```css
:focus-visible { outline: 2px solid var(--cs-focus); outline-offset: 2px; }
```

- 输入框 / 下拉额外加 `border-color: var(--cs-primary)`。
- **禁止** `outline: none` 而无替代；禁止用 `box-shadow` 单环（在 `overflow:hidden` 容器里会被裁掉）。
- 实测两主题下焦点环对 surface / canvas / sunken / primary-tint 均 ≥3:1：浅 6.59–8.04，深 6.64–8.76。

### 6.2 Skip-link

shell 内第一个可聚焦元素；默认 `position:absolute; left:-9999px`；`:focus` 时变 `position:fixed; top:12px; left:12px; z-index:50`，底 `raised`、`shadow-md`、`radius-md`、padding `sp-2 sp-4`、`text-body`/600。文案：「跳到主要内容」。

### 6.3 aria-live 播报

- 全局一个 `<div aria-live="polite" class="sr-only">`；危险 / 阻塞用独立 `<div aria-live="assertive">`。
- **播报**：阶段推进、提交成功、评分完成 / 失败、保存成功、服务连接状态变化、删除完成。
- **不播报**：轮询 1–2s 的中间态、码点计数变化、骨架出现。
- 播报内容是一句完整中文（如「已进入第 3 阶段：对比替代方案」），不播代码或 ID。

不播报轮询中间态，否则读屏会被刷屏，用户会直接关掉播报。

### 6.4 不仅靠颜色（硬约束表）

| 信息 | 必须同时具备的通道 |
| --- | --- |
| 证据 | 暖赭底 + 深赭字 + 2px 下划线 / 3px 左条 + 「证据」pill 文字 |
| 徽标状态 | tint 底 + on-tint 字 + 6px 实色点或图标 |
| 维度等级 | 1–5 实心 / 空心圆点（**直径 8px，间距 4px**，2026-11-23 · t11 验收后修订钉住：空心点带 1px `border-strong` 描边，4px 会糊成一团）+ 等宽数字 + 「已观察 / 未观察到 / 不适用」文字 |
| 步骤器 | 填充 / 2px 描边 / ✓ 图标 |
| 激活导航 | 背景 + 文字色 + 字重 600 + 左侧 3px 指示条 |
| 表单错误 | `danger` 边框 + 警告图标 + 文字说明 |
| 焦点 | outline + 边框变色 |
| 图表序列 | 色相 + 线型（实线 / 虚线）+ 图例文字 + 等价数据表 |

### 6.5 键盘路径

- 所有交互元素可 Tab 到达，Tab 顺序与视觉顺序一致：rail → 页头 → 主内容。
- 对话框：焦点陷阱、Escape 关闭、关闭后焦点返回触发元素、打开时焦点进面板。
- 抽屉：Escape 关闭、关闭后焦点回菜单按钮、打开时焦点移入抽屉第一项。
- 删除 / 放弃确认：默认焦点在「取消」（安全默认）。
- 步进器与图表不是交互件时不可聚焦；图表缩放等增强功能必须是可选叠加，不阻塞键盘主路径。
- 无鼠标依赖：练习页全程可键盘完成（Tab 到作答区 → 输入 → Ctrl+Enter 提交）。

### 6.6 reduced-motion

```css
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after {
    animation-duration: .01ms !important; animation-iteration-count: 1 !important;
    transition-duration: .01ms !important; scroll-behavior: auto !important;
  }
}
```

外加：骨架 shimmer 改静态 `sunken` + `opacity:.7`（文字保留）；对话框去掉 `backdrop-filter`；卡片 hover 去掉 `translateY`；主题切换不做整页过渡。

> **2026-11-23 · t11 验收后修订（F-05）**：loading spinner 是上述全局规则的**唯一例外**——reduced-motion 下放慢到 1.2s 而非停止。理由：spinner 承担"进行中"的唯一视觉语义，若按全局规则压到 0.01ms 会静止成实心圆环，被误判为卡死；放慢既保留语义又降低前庭刺激。

动效在本产品里只有"反馈"职责（hover、loading、阶段推进），没有任何信息只由动画承载，因此可以整体安全降级。

### 6.7 其他桌面端约定

- `color-scheme` 随主题声明；`accent-color: var(--cs-primary)`（原生复选框 / 单选 / 进度条跟随主色）。
- `-webkit-font-smoothing: antialiased`；中文标题 `text-wrap: pretty` 避免孤字。
- `user-select: none` 只用于导航、按钮、徽标、步骤器；正文、证据引文、表格数值**必须可选中复制**（学生要能复制自己的证据）。
- `overscroll-behavior: contain` 防止主滚动区带动 rail。
- 触达目标最小 32×32px（图标按钮 40×40 优先）。
- **选区配色**（2026-11-23 · t11 验收后修订补记）：`::selection` 用 `primary-tint-strong` 底 + `primary-on-tint` 字。规范原未规定；取值全部来自令牌（不引入新色），且与学生主动"复制证据"的高频动作同色系，选中态与证据高亮在语感上连贯。

---

## 7. Tailwind `@theme` 令牌映射

本文所有令牌与 CSS 变量名、Tailwind 工具类的对应关系。分两层：**运行时语义层 `--cs-*`**（随主题切换）+ **Tailwind 主题层**（映射到工具类）。

### 7.1 运行时语义层 `--cs-*`（随 `data-theme` 切换）

浅色主题（`:root` 默认）：

```css
:root, :root[data-theme="light"] {
  color-scheme: light;

  /* 背景 */
  --cs-canvas: #EDF0F6;   --cs-surface: #FFFFFF;  --cs-sunken: #E3E9F2;
  --cs-raised: #FFFFFF;   --cs-scrim: rgb(19 26 38 / 44%);

  /* 文字 */
  --cs-text-primary: #131A26;   --cs-text-secondary: #4B586D;
  --cs-text-tertiary: #606876;  --cs-disabled-text: #606876;
  --cs-disabled-bg: #E3E9F2;

  /* 边框 */
  --cs-border-subtle: #DCE2EC;  --cs-border-strong: #68748A;
  /* 控件 hover 边框（§4.4「边框加深至」的取值，单独成令牌以避免组件硬编码） */
  --cs-border-strong-hover: #5F6B80;

  /* 主色 · 砚蓝 */
  --cs-primary: #2C4E92;            --cs-primary-hover: #35589E;
  --cs-primary-active: #22406F;     --cs-primary-tint: #E8EEF9;
  --cs-primary-tint-strong: #D8E3F6; --cs-primary-on-tint: #1E3A6E;
  --cs-on-primary: #FFFFFF;

  /* 辅助色 · 青瓷 */
  --cs-accent: #0B6E6D;           --cs-accent-hover: #0C7C7B;
  --cs-accent-active: #08595A;    --cs-accent-tint: #E2F1F0;
  --cs-accent-on-tint: #075857;   --cs-on-accent: #FFFFFF;

  /* 语义色 */
  --cs-success: #17714A;  --cs-success-tint: #E3F3EA;  --cs-success-on-tint: #0F5334;
  --cs-warning: #8A5A00;  --cs-warning-tint: #FBF0DC;  --cs-warning-on-tint: #6B4600;
  --cs-danger: #B3261E;   --cs-danger-hover: #C42B22;  --cs-danger-active: #93201A;
  --cs-danger-tint: #FBE9E7;  --cs-danger-on-tint: #8C1D18;
  --cs-info: #1F5FA8;     --cs-info-tint: #E6F0FA;     --cs-info-on-tint: #17497E;

  /* 证据高亮 */
  --cs-evidence-bg: #FDF3D7;   --cs-evidence-text: #5A4108;
  --cs-evidence-mark: #A87C21; --cs-evidence-tag-bg: #5A4108;
  --cs-evidence-tag-text: #FFFFFF;

  /* 焦点 / 图表 */
  --cs-focus: #2C4E92;
  --cs-chart-1: #2C4E92;  --cs-chart-2: #0B6E6D;
  --cs-chart-3: #B0531F;  --cs-chart-4: #6A4C93;
  --cs-chart-grid: #E3E9F2;  --cs-chart-axis-text: #4B586D;

  /* 阴影 */
  --cs-shadow-xs: 0 1px 2px rgb(19 26 38 / 6%);
  --cs-shadow-sm: 0 1px 3px rgb(19 26 38 / 8%), 0 1px 2px rgb(19 26 38 / 4%);
  --cs-shadow-md: 0 4px 12px rgb(19 26 38 / 10%), 0 1px 3px rgb(19 26 38 / 6%);
  --cs-shadow-lg: 0 16px 40px rgb(19 26 38 / 16%), 0 2px 8px rgb(19 26 38 / 8%);
}
```

深色主题（`:root[data-theme="dark"]`，与上方同名变量一一对应）：

```css
:root[data-theme="dark"] {
  color-scheme: dark;

  --cs-canvas: #0E1420;   --cs-surface: #161E2C;  --cs-sunken: #0A1018;
  --cs-raised: #1C2637;   --cs-scrim: rgb(4 7 12 / 62%);

  --cs-text-primary: #E8EDF5;   --cs-text-secondary: #A8B6CB;
  --cs-text-tertiary: #7E8DA3;  --cs-disabled-text: #7E8DA3;
  --cs-disabled-bg: #0A1018;

  --cs-border-subtle: #273245;  --cs-border-strong: #61748F;
  --cs-border-strong-hover: #6E819E;

  --cs-primary: #7FA0E8;            --cs-primary-hover: #93B0EE;
  --cs-primary-active: #6B8FDF;     --cs-primary-tint: #1B2946;
  --cs-primary-tint-strong: #243459; --cs-primary-on-tint: #C3D3F5;
  --cs-on-primary: #0E1420;

  --cs-accent: #4FB3B1;           --cs-accent-hover: #63C2C0;
  --cs-accent-active: #3B9C9A;    --cs-accent-tint: #10302F;
  --cs-accent-on-tint: #A5DCDA;   --cs-on-accent: #06181A;

  --cs-success: #4FBF8B;  --cs-success-tint: #10291F;  --cs-success-on-tint: #9BDCB9;
  --cs-warning: #E0A94A;  --cs-warning-tint: #2B2210;  --cs-warning-on-tint: #F0CE93;
  --cs-danger: #F0837C;   --cs-danger-hover: #F4978F;  --cs-danger-active: #D96A63;
  --cs-danger-tint: #2E1715;  --cs-danger-on-tint: #F6B3AC;
  --cs-info: #7FB2EE;     --cs-info-tint: #152438;     --cs-info-on-tint: #B9D4F7;

  --cs-evidence-bg: #3A2E12;   --cs-evidence-text: #F2D9A0;
  --cs-evidence-mark: #A07930; --cs-evidence-tag-bg: #F2D9A0;
  --cs-evidence-tag-text: #221A08;

  --cs-focus: #8FB0F0;
  --cs-chart-1: #7FA0E8;  --cs-chart-2: #4FB3B1;
  --cs-chart-3: #E39A5F;  --cs-chart-4: #B39DDB;
  --cs-chart-grid: #273245;  --cs-chart-axis-text: #A8B6CB;

  --cs-shadow-xs: 0 1px 2px rgb(0 0 0 / 40%);
  --cs-shadow-sm: 0 1px 3px rgb(0 0 0 / 45%), 0 1px 2px rgb(0 0 0 / 30%);
  --cs-shadow-md: 0 4px 12px rgb(0 0 0 / 50%), 0 1px 3px rgb(0 0 0 / 35%);
  --cs-shadow-lg: 0 16px 40px rgb(0 0 0 / 60%), 0 2px 8px rgb(0 0 0 / 40%);
}
```

跟随系统（未显式选择主题时，与深色同值；建议用构建期复制或自定义属性继承，避免两份手抄值漂移）：

```css
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]):not([data-theme="dark"]) { color-scheme: dark; }
}
```

静态令牌（不随主题变化）：

```css
:root {
  --cs-font-sans: system-ui, -apple-system, "Segoe UI", Roboto, "PingFang SC",
    "Hiragino Sans GB", "Microsoft YaHei UI", "Microsoft YaHei",
    "Noto Sans CJK SC", "Source Han Sans SC", "WenQuanYi Micro Hei", sans-serif;
  --cs-font-mono: ui-monospace, "SFMono-Regular", "Cascadia Code", "Cascadia Mono",
    "Consolas", "Liberation Mono", "Menlo", "Noto Sans Mono CJK SC", monospace;

  --cs-sp-1: 4px;   --cs-sp-2: 8px;   --cs-sp-3: 12px;  --cs-sp-4: 16px;
  --cs-sp-5: 20px;  --cs-sp-6: 24px;  --cs-sp-7: 32px;  --cs-sp-8: 40px;
  --cs-sp-section: 48px;   --cs-sp-page-top: 24px;

  --cs-radius-sm: 4px;   --cs-radius-md: 8px;   --cs-radius-lg: 12px;
  --cs-radius-xl: 16px;  --cs-radius-full: 9999px;

  --cs-content-max: 1120px;   --cs-content-max-narrow: 640px;
  --cs-content-max-wide: 1280px;  --cs-content-max-answer: 760px;
  --cs-rail-width: 248px;     --cs-rail-width-compact: 64px;
  --cs-header-height: 72px;
}
```

### 7.2 Tailwind 主题层映射

```css
@import "tailwindcss";

/* 颜色 / 阴影 → @theme inline，让工具类直接指向运行时变量，主题切换即时生效 */
@theme inline {
  /* 背景 */
  --color-canvas: var(--cs-canvas);
  --color-surface: var(--cs-surface);
  --color-sunken: var(--cs-sunken);
  --color-raised: var(--cs-raised);
  --color-scrim: var(--cs-scrim);

  /* 文字 */
  --color-ink: var(--cs-text-primary);
  --color-ink-soft: var(--cs-text-secondary);
  --color-ink-faint: var(--cs-text-tertiary);
  --color-disabled: var(--cs-disabled-text);
  --color-disabled-bg: var(--cs-disabled-bg);

  /* 边框 */
  --color-line: var(--cs-border-subtle);
  --color-line-strong: var(--cs-border-strong);
  --color-line-strong-hover: var(--cs-border-strong-hover);

  /* 主色 */
  --color-primary: var(--cs-primary);
  --color-primary-hover: var(--cs-primary-hover);
  --color-primary-active: var(--cs-primary-active);
  --color-primary-tint: var(--cs-primary-tint);
  --color-primary-tint-strong: var(--cs-primary-tint-strong);
  --color-primary-on-tint: var(--cs-primary-on-tint);
  --color-on-primary: var(--cs-on-primary);

  /* 辅助色 */
  --color-accent: var(--cs-accent);
  --color-accent-hover: var(--cs-accent-hover);
  --color-accent-active: var(--cs-accent-active);
  --color-accent-tint: var(--cs-accent-tint);
  --color-accent-on-tint: var(--cs-accent-on-tint);
  --color-on-accent: var(--cs-on-accent);

  /* 语义色 */
  --color-success: var(--cs-success);
  --color-success-tint: var(--cs-success-tint);
  --color-success-on-tint: var(--cs-success-on-tint);
  --color-warning: var(--cs-warning);
  --color-warning-tint: var(--cs-warning-tint);
  --color-warning-on-tint: var(--cs-warning-on-tint);
  --color-danger: var(--cs-danger);
  --color-danger-hover: var(--cs-danger-hover);
  --color-danger-active: var(--cs-danger-active);
  --color-danger-tint: var(--cs-danger-tint);
  --color-danger-on-tint: var(--cs-danger-on-tint);
  --color-info: var(--cs-info);
  --color-info-tint: var(--cs-info-tint);
  --color-info-on-tint: var(--cs-info-on-tint);

  /* 证据 */
  --color-evidence-bg: var(--cs-evidence-bg);
  --color-evidence-text: var(--cs-evidence-text);
  --color-evidence-mark: var(--cs-evidence-mark);
  --color-evidence-tag-bg: var(--cs-evidence-tag-bg);
  --color-evidence-tag-text: var(--cs-evidence-tag-text);

  /* 焦点 / 图表 */
  --color-focus: var(--cs-focus);
  --color-chart-1: var(--cs-chart-1);
  --color-chart-2: var(--cs-chart-2);
  --color-chart-3: var(--cs-chart-3);
  --color-chart-4: var(--cs-chart-4);
  --color-chart-grid: var(--cs-chart-grid);
  --color-chart-axis: var(--cs-chart-axis-text);

  /* 阴影 */
  --shadow-xs: var(--cs-shadow-xs);
  --shadow-sm: var(--cs-shadow-sm);
  --shadow-md: var(--cs-shadow-md);
  --shadow-lg: var(--cs-shadow-lg);
}

/* 字体 / 字号 / 字重 / 行高 / 间距 / 圆角 / 布局尺寸 → 静态，普通 @theme */
@theme {
  --font-sans: var(--cs-font-sans);
  --font-mono: var(--cs-font-mono);

  /* 字号（Tailwind v4 的 --text-*--line-height / --font-weight 组合语法） */
  --text-display: 32px;  --text-display--line-height: 39px;  --text-display--font-weight: 600;
  --text-h1: 24px;       --text-h1--line-height: 31px;       --text-h1--font-weight: 600;
  --text-h2: 20px;       --text-h2--line-height: 27px;       --text-h2--font-weight: 600;
  --text-h3: 18px;       --text-h3--line-height: 25px;       --text-h3--font-weight: 600;
  --text-body: 15px;     --text-body--line-height: 26px;     --text-body--font-weight: 400;
  --text-help: 13px;     --text-help--line-height: 21px;     --text-help--font-weight: 400;
  --text-micro: 12px;    --text-micro--line-height: 18px;    --text-micro--font-weight: 500;

  /* 字重 */
  --font-weight-normal: 400;
  --font-weight-medium: 500;
  --font-weight-semibold: 600;
  --font-weight-bold: 700;   /* 仅品牌字标与报告综合分 */

  /* 间距（4px 基座 + 8px 主导） */
  --spacing-1: 4px;   --spacing-2: 8px;   --spacing-3: 12px;  --spacing-4: 16px;
  --spacing-5: 20px;  --spacing-6: 24px;  --spacing-7: 32px;  --spacing-8: 40px;
  --spacing-section: 48px;   --spacing-page-top: 24px;

  /* 圆角 */
  --radius-sm: 4px;   --radius-md: 8px;   --radius-lg: 12px;
  --radius-xl: 16px;  --radius-full: 9999px;

  /* 布局尺寸 */
  --spacing-content: 1120px;   --spacing-content-narrow: 640px;
  --spacing-content-wide: 1280px;  --spacing-content-answer: 760px;
  --spacing-rail: 248px;       --spacing-rail-compact: 64px;
  --spacing-header: 72px;

  /* 断点（Tauri 窗口可缩放） */
  --breakpoint-compact: 860px;
  --breakpoint-narrow: 860px;
}
```

### 7.3 令牌 → 工具类速查

| 设计令牌 | CSS 变量 | Tailwind 工具类示例 |
| --- | --- | --- |
| 画布 | `--color-canvas` | `bg-canvas` |
| 表面 | `--color-surface` | `bg-surface` |
| 下沉 | `--color-sunken` | `bg-sunken` |
| 抬升 | `--color-raised` | `bg-raised` |
| 正文文字 | `--color-ink` | `text-ink` |
| 次要文字 | `--color-ink-soft` | `text-ink-soft` |
| 弱文字 | `--color-ink-faint` | `text-ink-faint` |
| 装饰边框 | `--color-line` | `border-line` |
| 控件边框 | `--color-line-strong` | `border-line-strong` |
| 控件 hover 边框 | `--color-line-strong-hover` | `border-line-strong-hover` |
| 主色 | `--color-primary` | `bg-primary` `text-primary` `border-primary` |
| 主色悬停 | `--color-primary-hover` | `bg-primary-hover` |
| 主色按下 | `--color-primary-active` | `bg-primary-active` |
| 主色淡底 | `--color-primary-tint` | `bg-primary-tint` `text-primary-on-tint` |
| 辅助色 | `--color-accent` | `bg-accent` `text-accent` |
| 语义色 | `--color-success` 等 | `text-danger` `bg-warning-tint` `text-warning-on-tint` |
| 证据 | `--color-evidence-*` | `bg-evidence-bg` `text-evidence-text` `decoration-evidence-mark` |
| 焦点 | `--color-focus` | `outline-focus`（配 `outline-2 outline-offset-2`） |
| 字号 | `--text-h1` 等 | `text-h1` `text-body` `text-micro` |
| 字重 | `--font-weight-semibold` | `font-semibold` `font-medium` |
| 间距 | `--spacing-5` 等 | `p-5` `gap-6` `mb-section` `mt-page-top` |
| 圆角 | `--radius-lg` 等 | `rounded-lg` `rounded-full` |
| 阴影 | `--shadow-sm` 等 | `shadow-sm` `shadow-md` `shadow-lg` |
| 内容宽度 | `--spacing-content` | `max-w-content` `max-w-content-narrow` `max-w-content-wide` |
| rail 宽度 | `--spacing-rail` | `w-rail`（compact: `w-rail-compact`） |

### 7.4 实施注意事项

1. **`@theme inline` 只用于会随主题变化的值**（颜色、阴影）。把静态值也放进去会导致主题切换不生效。
2. **深色主题不要在 `@theme` 里写第二套色值**——所有色值必须来自 `--cs-*`，否则会出现"Tailwind 缓存了一套、运行时有一套"的漂移。
3. `--text-*--line-height` 与 `--text-*--font-weight` 是 Tailwind v4 的组合语法；若项目版本不支持，退回在组件层用 `leading-*` / `font-*` 显式指定。
4. 阴影用 `--shadow-*` 命名会**覆盖 Tailwind 默认的 `shadow-sm/md/lg` 语义**——这是有意的（本规范的阴影值就是默认值）。后续不得按 Tailwind 默认值推测本项目阴影。
5. `--spacing-content*` 放进 `--spacing-*` 命名空间是为了让 `max-w-content` 这类工具类自动生成；若与 Tailwind 默认 spacing 比例冲突，可改放 `--container-*` 并用 `max-w-[var(--container-content)]`。
6. 断点只定义 `compact` / `narrow` 两个自定义档；`wide` / `standard` 用 Tailwind 默认的 `xl`(1280) / `lg`(1024) 反向表达即可。
7. `--cs-*` 命名空间是运行时唯一事实来源；组件样式**不得**硬编码任何色值 / 间距 / 圆角，一律走工具类或 `var(--cs-*)`。

---

## 8. 验收清单（t11 设计验收基准）

以下每一条均可客观核验，作为设计验收的唯一基准。

| # | 验收项 | 核验方法 |
| --- | --- | --- |
| A1 | 全部色值来自 `--cs-*`，无硬编码十六进制 | grep 组件源码中的 `#` 十六进制色值，命中数 = 0（品牌标志除外） |
| A2 | 浅色 65 对 / 深色 65 对对比度达标 | 运行对比度校验脚本，输入 `--cs-*` 变量表，断言正文 ≥4.5:1、UI ≥3:1，0 失败 |
| A3 | `border-strong` 用于所有控件边界 | 输入框 / 下拉 / 复选框描边取 `--cs-border-strong`，未取 `--color-line` |
| A4 | 证据高亮四通道齐全 | 行内 `<mark>` 有背景 + 文字色 + 2px 下划线 + 「证据」pill；引文块有左侧 3px 条 |
| A5 | 维度等级无红绿、无 0 分渲染 | 等级用 1–5 实心 / 空心圆点 + 等宽数字 + 文字状态；`not_observed` 不显示 0 |
| A6 | 徽标三通道 | 每个徽标有 tint 底 + on-tint 字 + 实色点或图标 |
| A7 | 激活导航四通道 | 背景 + 文字色 + 字重 600 + 左侧 3px 指示条 + `aria-current="page"` |
| A8 | 焦点环统一 | `:focus-visible { outline: 2px solid var(--cs-focus); outline-offset: 2px; }`；无 `outline:none` 而无替代 |
| A9 | skip-link 存在且可用 | shell 第一个可聚焦元素，聚焦时可见，`href="#main"` |
| A10 | aria-live 播报范围正确 | 播报阶段推进 / 提交 / 评分终态 / 保存 / 连接状态；不播轮询中间态与码点计数 |
| A11 | reduced-motion 降级 | 开启系统减少动效后，骨架静止、对话框无 blur、卡片无 translateY |
| A12 | 键盘路径完整 | 对话框焦点陷阱 + Escape + 焦点归还；删除确认默认焦点在「取消」；练习页可纯键盘完成 |
| A13 | 图表有等价数据 | 每个 `<figure>` 有 `role="img"` + `aria-label` + `<figcaption>` + `<details>` 等价表 |
| A14 | 布局令牌落地 | rail 248px / compact 64px；内容宽度 1120 / 640 / 1280 / 760；页头 `min-height:72px` |
| A15 | 间距节奏落地 | 卡片内边距 20px、网格 gap 24px、模块间距 40px、页头下边距 24px |
| A16 | 字体落地 | 零 Web 字体；正文 15px/1.70；`text-micro` 一律 500 字重；700 仅两处 |
| A17 | 深色主题完整 | 三态切换可用；深色下无未定义变量（计算值为空即失败） |
| A18 | 文字可选中 | 正文 / 证据引文 / 表格数值可选中复制；导航 / 按钮 / 徽标 `user-select:none` |

---

## 9. 与其他文档的关系

| 文档 | 关系 |
| --- | --- |
| [docs/architecture.md](docs/architecture.md) | 上位产品与架构决策；本文的领域约束（证据锚定、阶段推进、不可比、不排名）来自该文档及其下游 |
| [docs/domain-and-api.md](docs/domain-and-api.md) | 状态机与接口契约，决定组件清单与状态集合 |
| [docs/ai-and-scoring.md](docs/ai-and-scoring.md) | 6 维量表与证据结构，决定报告页与等级展示规则 |
| [.local/design-foundation.md](.local/design-foundation.md) | 设计推导全过程与 130 对 WCAG 实算记录（本地工作区，不入版本库） |
| `apps/desktop/` | 实现载体；本文令牌由 t4 落地为该目录下的 Tailwind 主题与组件样式 |

---

> **本规范为 AI 职业情境模拟与能力诊断平台桌面应用的原创设计，apps/desktop 为实现载体。**
