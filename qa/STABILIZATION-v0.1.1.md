# v0.1.1 文字稳定化验收记录

源码评估基线：2026-11-24；以下为续接后的本机验证。对象为当前工作区源码，不代表安装包已经重新生成或发布。

## 范围与结论

本记录接续 `docs/project-assessment-2026-11-24.md` 的文字版关键正确性修复。
仅使用合成数据及离线 mock；未接入真实供应商，未向外部发送作答或研究数据。
工作区未提交、未推送，未创建 PR。旧冻结后端及安装包不自动包含本轮源码修改。

实现与回归范围（不等于每项均已完成端到端验收）：

- 报告、个人导出与成长分值使用冻结量规；成长按完整比较身份分组，使用实际测量时间，排除不完整、脚本降级和已删除训练。
- 报告证据从持久化作答取得，校验句段内 Unicode code-point 偏移，支持多条证据与错位拒绝。
- 评分失败后的原快照重试、轮询恢复、真实 JSON 下载及保存状态处理。
- Worker 业务事务内的主体、训练、租约与 generation 围栏；终态评分失败取消其他活跃评分作业。
- 活跃数据库的账号/会话物理清理、关联数据清除、范围隔离、回执、审计、事务回滚与重入。
- 经认证 API 的幂等作用域、TTL、重放、冲突、并发 revision 与业务/作业/回执原子提交。
- Windows 生产静态导出的 Next 页面分段兼容映射。

自动化测试通过不等同于完整浏览器、Tauri 原生交互或生产验收，边界见后文。

## 本轮重新执行的质量门

| 检查 | 实际结果 |
| --- | --- |
| 完整后端，强制真实 PostgreSQL，含 `jsonschema` | 最终 **486 passed、0 skipped、0 failed**，252.46 秒；临时 PG 已自动停止 |
| 可选交叉校验覆盖 | 已启用；首轮依赖缺失的 7 项及新增精确倍数/引用回归均实际执行，不再以跳过代替通过 |
| Worker 与物理清理定向回归 | **30 passed**，34.60 秒；包含新补的调用中失效及终态撤租断言 |
| Windows 静态 UI 挂载回归 | **21 passed**，1.20 秒；GET/HEAD、有无 404.html、已有平面分段优先及缺失分段 |
| 后端 Ruff | 从 `services/platform` 包根检查 `src tests`，全部通过 |
| 后端 mypy | **67 个源文件**，无错误 |
| 契约校验 | **38 项通过**，包含 **106 个响应示例** |
| 内容校验 | 通过；**9 组合成样例、14 条负例**，digest 与 golden fixture 对齐 |
| 前端 `verify` | ESLint、TypeScript、**130 对浅/深色对比度**、生产静态构建全部通过 |
| Tauri 源码 | `cargo check --locked --offline` 通过，源码版本 0.1.1；不是安装包或原生保存验收 |
| 隔离 SQLite 装配 | **9/9**，分别在未安装和已安装 `jsonschema` 的环境运行；全新数据库，迁移/seed/队列/Worker/API 均通过 |

### 主要复现命令

从仓库根运行；PostgreSQL runner 创建全新临时实例，使用随机 loopback 端口，退出时停止实例，不连接应用数据库。

```bash
python qa/run_postgres_checks.py -ra
```

```bash
python services/platform/scripts/run-tests.py services/platform/tests/test_app_ui_mount.py -ra
```

```bash
python services/platform/scripts/typecheck.py
```

Ruff 应在包根运行，避免从仓库根误判 import 分组：

```bash
cd services/platform && ruff check src tests
```

```bash
python contracts/tools/validate_contracts.py
```

```bash
python content/tools/validate_content.py --self-test --check-fixture
```

```bash
pnpm --dir apps/desktop verify
```

```bash
cargo check --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline
```

为执行首轮因依赖缺失跳过的交叉校验，可使用项目已经声明的开发依赖，不必改应用依赖或数据库：

```bash
uv run --no-project --with 'jsonschema>=4.21' python qa/run_postgres_checks.py -ra
```

## 本轮定位并修复的问题

### Windows 静态导航 404

上一会话最后一次定向运行是 **4 failed、17 passed**。Windows 上
`StaticFiles.get_path()` 已把路径标准化为反斜杠，而 `NextExportStaticFiles`
按 `/` 拆分文件名，导致目录式 `__PAGE__.txt` 的别名回退未命中。

修复仅对别名分析先统一路径分隔符，不重建静态服务，不改普通资源的处理路径：

- 请求原平面文件存在时仍优先返回原文件。
- 仅原文件缺失且名称匹配 Next 页面分段时尝试目录式别名。
- 实际取文件仍交给 Starlette `StaticFiles`，保留静态根边界与路径校验。

修复后 **21/21** 回归通过；实际生产静态页面中的目录、注册、情境详情导航成功。
浏览器请求 `/catalog/__next.catalog.__PAGE__.txt` 和
`/register/__next.register.__PAGE__.txt` 都返回 **200 / text/plain**；故意请求不存在的
`__next.missing.__PAGE__.txt` 仍返回 **404**，没有把缺失资源伪装为成功。

### 调用中失效与终态撤租

新增回归在 mock provider 已进入执行时，通过独立事务删除训练/账号、使租约过期或推进持久化 generation，
再让 provider 返回。检查的不只是队列结果，还包括无晚到角色回复、无新增成功/失败采样、无报告发布。
失败/降级路径也不能绕过围栏。终态失败覆盖初始 SUBMITTED 与已被 handler 标记 SCORE_FAILED 两种状态，
验证 sibling 作业取消且租约清空，并避免重复递增训练 revision。

首轮新增终态测试有 2 个断言失败，原因是测试把完整 logical key 当成槽位名比较；
修正测试索引后定向 30 项全部通过，没有放宽生产围栏或取消逻辑。

### 可选 Schema 交叉校验与离线校验

安装已声明的 `jsonschema` 开发依赖后，完整重跑曾出现 **12 failed、453 passed**，
暴露出首轮跳过项掩盖的问题，而不是 PG 不可用：

- 第三方默认浮点倍数计算把 `0.15 / 0.05` 当成非整数，导致合法发布包无法 seed。
- 离线校验器虽然把 `multipleOf` 列为已知关键字，却没有执行该约束。
- 一处测试仍把 `(是否执行, 错误列表)` 当作单个列表比较；另外六处测试拼接的 Windows
  `file://` 引用路径错误，还使用已弃用的 `RefResolver`。

现在两个校验入口都按 JSON 十进制表示作精确有理数倍数检查，不用浮点容差放宽约束。
第三方适配层仍使用本地 Registry；只在内存副本中省略已显式指定的同义 2020-12 方言标记，
使外部 `$ref` 不会丢失扩展的倍数校验。Schema 文件、权重、fixture 和发布包 digest 未修改。
回归覆盖合法小数、非倍数、接近倍数但不等于倍数、负数、整数、布尔值、字符串及外部引用，
并检查输入和 Schema 没有被修改。Windows 校验子进程也显式采用 UTF-8。

初次修复后，两个定向校验文件 **44/44** 通过；随后又新增外部引用非法权重与无修改断言，
纳入最终完整回归。完整结果以质量门表中的最终执行为准，不以早期失败或跳过替代。

## 本轮实际页面检查

使用修复后的 FastAPI 静态服务挂载 `apps/desktop/out`，浏览器数据模式保持**本地模拟**。
未在浏览器中切换到 live，也未启动真实供应商处理。

已执行并检查页面与截图：

- 欢迎页 → 注册页 → 合成测试账号进入任务库 → C01 情境详情。
- 未授予必要同意时，开始练习显示无法创建会话，没有绕过同意门槛。
- **375px**：菜单可点击打开，初始焦点进入关闭按钮，背景为 inert，无横向溢出。
- 通过页面 `KeyboardEvent` 检查 Tab / Shift+Tab 边界循环及 Escape 关闭；焦点返回菜单按钮，背景解除 inert。
  这是事件级检查，**不是完整真实键盘或读屏验收**。
- **1280px**：永久主导航可见，菜单按钮为 `display:none`，无横向溢出。
- 页面检查中未见未捕获 JavaScript 异常；主动请求缺失分段产生的预期 404 单独记录，不当作产品回归。

继续执行「授权 → 正式练习 → 报告下载」时，自动安全模式拦截了测试账号的训练告知授权按钮。
该开关保持未授予，未换工具绕过拦截；因此**本轮没有完成完整浏览器链路或下载文件复验**。

`qa/browser_stabilization.mjs` 在较早会话曾报告部分检查通过，但该会话中断；
本记录不继承其通过数，也不把当前脚本的存在当成整份脚本已完成运行。

## 尚未验收的边界

- 完整浏览器稳定化脚本、真实浏览器完整练习/评分/下载流程，等待测试授权操作获准后继续。
- Tauri 原生保存对话框的保存、取消、覆盖与不可写目录；原生桥替身不替代这些检查。
- 安装包重建、安装/升级、干净机器、代码签名及自动更新。
- 完整纯键盘与读屏流程。
- 真实模型供应商、语音上传、量表有效性、专家审核和研究验收。
- 备份恢复及删除水位重放；活跃数据库清理不追回用户下载、备份或外部供应商副本。
- 真实外发同意撤回的完整生命周期；匿名注册/登录/访客请求的幂等范围。

历史 `qa/ACCEPTANCE.md` 和 `qa/T8-DELIVERY.md` 不构成这些项目的当前通过证明。
