# 版本清单

**0.8.0 · Windows x64 · 中文 MSI 和 EXE · 2026-12-27**

[下载 Windows x64 安装包](https://github.com/zhaoxc857/chuyan_AItech/releases/tag/v0.8.0) · [版本说明及验证范围](docs/releases/0.8.0.md) · [模型连接说明](docs/chatgpt-and-feedback.md)

## 1. 组件与业务基线

| 组件 | 当前源码版本 / 标识 | 来源与边界 |
| --- | --- | --- |
| Python API / Worker | `career-sim-platform 0.8.0`，`__version__=0.8.0` | `services/platform/pyproject.toml`、`src/career_sim/__init__.py` |
| Web UI | `@career-sim/desktop 0.8.0` | `apps/desktop/package.json` |
| Tauri 壳 | `career-sim-desktop 0.8.0` | `Cargo.toml`、`Cargo.lock`、`tauri.conf.json` |
| 契约 | OpenAPI `1.2.0` | `contracts/openapi/v1.json` |
| 枚举基线 | `schemaVersion=1.2.0` | `contracts/enums.json` |
| 数据库结构 | 28 张模型表，迁移 head `0008`，链 `0001→0002→0003→0004→0005→0006→0007→0008` | SQLAlchemy 模型及 `services/platform/migrations/versions/`；`0004` 增加 BYOK 连接元数据表，`0005` 增加 `assessment_snapshots.release_content_digest`，`0006` 支持 BYOK 多槽位与辅助指标，`0007` 增加受控施测字段（`controlled_mode`、`study_arm`、`timepoint`、`form_id`），`0008` 增加本机复练草稿与目标 |
| 内容目录 | 22 个发布任务（`I01–I09`、`C01-v4/C02–C07`、`P01–P06`），其中 18 道日常练习。保留卷 A（`I01+C01-v4`）、B（`I02+P01`）各覆盖 18 项指标 | `content/catalog.json`；mock 基线，量规锚点待两轮专家审定 |
| C01 发布内容 | `c01 v4`，摘要 `sha256:2503658344f48cd574e26daccb19361fbdfafe218646773b3fc3817507938076` | `content/c01/release.c01.json` |
| 云评审规则 | `rev-v5` | 支持回读历史协议报告，复盘时核对原话与跨轮更正 |
| 训练模型配置 | `mock-poc-01` 与运行时 `ProviderResolver` | 新建离线演示评审使用 `mock-judge-demo-v8`，普通练习支持配置外部模型 |
| DeepSeek API | 角色和评审可分别配置 | 本轮开发使用合成作答和真实 `deepseek-flash` 进行训练接口测试，详见[实测范围](docs/releases/0.8.0.md) |
| ChatGPT 套餐 | 本机账号可选已授权模型 | [历史订阅验收](docs/releases/chatgpt-windows-check.md)对应 0.6.7，本次未使用真实 ChatGPT 账号复测 |
| BYOK | `actor / judge / asr` 多槽位配置、安全凭据管理与真实双模型/ASR 接入 | 已支持基于 `ProviderResolver` 与本地 OpenAI 兼容模拟桩的全链路验证；外部真实供应商密钥按需联调 |

本轮完善普通练习中的角色反应、负面证据、逐轮复盘和复练对照。历史版本详见[逐版验证](docs/releases/roadmap-068-072.md)。

## 2. 关键输入与依赖锁摘要

以下 SHA-256 仅绑定本次清单列出的关键输入文件，不是完整源码树哈希，也不代表已构建产物哈希。

| 文件 | SHA-256 |
| --- | --- |
| `apps/desktop/pnpm-lock.yaml` | `190aaf3fcc30a16138b5d2765b6f4e3315757583d498c82dc8f3bcd0845358c3` |
| `services/platform/uv.lock` | `cbe780a529cebdc7a87edc5fef7abbcea371621a72968eb5ed8799e3e7236745` |
| `apps/desktop/src-tauri/Cargo.lock` | `3cd8a5c0f267c1027ea53550b02a6c9e66e2613fa9b8cfe8c4c82367a6e87970` |
| `contracts/openapi/v1.json` | `0e8e6d88e879c04cde28179741879aa5158af88db7b139aea635c64b10849424` |
| `contracts/enums.json` | `9ca8856b387963537da4bace32c69576881a01ff957dffdfc0136e4f036dfc2d` |
| `content/catalog.json` | `c4ed7dce63a8313ef9c48935ee6d091cc9d1cc3a02df82024b29f064d0d9769f` |
| `content/c01/release.c01.json` | `d327caedea7be671d74530dedfc38893f24415fa1d5652a106dde84b06457156` |

### Windows 安装包（`0.8.0`）

两个 Windows x64 安装包均未签名，任选其一。请核对下表或下载 [SHA256SUMS.txt](https://github.com/zhaoxc857/chuyan_AItech/releases/download/v0.8.0/SHA256SUMS.txt)。升级前请退出程序并备份本机练习数据。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.8.0-windows-x64-setup.exe` | `7a7fa78b26e0efe06eac9afae412d3335b7b874ab594bef12f90aa7f5bdc4fc0` |
| `CareerSim-0.8.0-windows-x64-zh-CN.msi` | `29273cf9a19c76d6184df5eac7289ec052db96b3a317c0dbb91de155dd7cc529` |

### 历史 Windows 安装包（`0.7.2`）

按生产配置构建后端、前端和桌面程序，仅本版生成中文 x64 MSI，未签名。测试条件和使用边界见[逐版验证](docs/releases/roadmap-068-072.md)。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.7.2-windows-x64-zh-CN.msi` | `236af544dd1cb9cb4091ef1a3aa20d5a522e07bd10e73846222713861180dea8` |

### 历史 Windows 安装包（`0.6.7`）

本机按生产配置重建后端、前端及桌面程序，仅发布中文 x64 MSI 构建产物，未签名。见 [Windows 首启与订阅验收记录](docs/releases/chatgpt-windows-check.md)。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.6.7-windows-x64-zh-CN.msi` | `476288b0346fff87adbc47bd4dae7086092fa5a1b4434296d54cf2dd8457b80c` |

### 历史试用版产物摘要（`0.6.6`）

Windows x64 本地构建，未做分发签名。安装包与本次验收文件逐字节一致。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.6.6-windows-x64-zh-CN.msi` | `7e5c8d6c47458f64aabaf4e87d440240f2ee831a1c631fe5d021dcf0c05ba4ed` |
| `CareerSim-0.6.6-windows-x64-setup.exe` | `6dc3ec66f5173815379e1f235da1774cb9f9d0e19274d8ddd46accef2c6cd3c1` |

### 历史试用版产物摘要（`0.6.5`）

Windows x64 本地构建，未做分发签名。安装包与本次验收文件逐字节一致。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.6.5-windows-x64-zh-CN.msi` | `6a1c21098b1007e7af81fa208856ab56ab3d9e498ea92be1468795bb94ef7f6e` |
| `CareerSim-0.6.5-windows-x64-setup.exe` | `43f42136e83125cf9e879304afb0e4c09e9fa65feb2042c0683c4f30a6e9a21f` |

### 历史试用版产物摘要（`0.6.4`）

Windows x64 本地构建，未做分发签名。安装包与本次验收文件逐字节一致。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.6.4-windows-x64-zh-CN.msi` | `2b1a20341cce884dba1a1871308eb9de3f2a7bdf39e7510a60b3ed78eead1b28` |
| `CareerSim-0.6.4-windows-x64-setup.exe` | `f1d42575d084951848a1d02b758333f4c2eaa3ca0ef6999dfc25171b8a27ed5f` |

### 历史试用版产物摘要（`0.6.3`）

Windows x64 本地构建，未做分发签名。安装包与本次验收文件逐字节一致。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.6.3-windows-x64-zh-CN.msi` | `d8c3ac4ba3f43c00b47acec02a76da1a344ca097f9bae377fda599850a5815aa` |
| `CareerSim-0.6.3-windows-x64-setup.exe` | `f19fc9418f19fbe7a51d6c4435d7e0f289916bfa281fdefc6ce473f4d69addcc` |

### 历史试用版产物摘要（`0.6.2`）

Windows x64 本地构建，未做分发签名。安装包与本次验收文件逐字节一致。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.6.2-windows-x64-zh-CN.msi` | `fa654430c352ec36d693bf2629b792d0f6ee7e0a7a78f4c33aeddf6b57f37902` |
| `CareerSim-0.6.2-windows-x64-setup.exe` | `ac75a96b2084485026eed3e8869f8b720e497f24bf12d418650ec9200d1fa1c3` |

### 历史试用版产物摘要（`0.6.1`）

Windows x64 本地构建，未做分发签名。安装包与本次验收文件逐字节一致。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.6.1-windows-x64-zh-CN.msi` | `660fc80be2dbb1e5215cd55075a744f4e7196cb08fb1afc1dcbab9b9196bd28d` |
| `CareerSim-0.6.1-windows-x64-setup.exe` | `6f55d42f694ae8200725bbe46e4613610d6758f7bf6dc1c1a0f8891ba2c841fc` |

### 历史试用版产物摘要（`0.6.0`）

Windows x64 本地构建，未做分发签名。安装包与本次验收文件逐字节一致。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.6.0-windows-x64-zh-CN.msi` | `db66dbd308cc3ee10fa0c6c5780264069fd2409718ae944a5cbff5ddbe65a00e` |
| `CareerSim-0.6.0-windows-x64-setup.exe` | `da69cf6b403fbb16d024ff6a25d7567fc4090c3de66137285d3f65faf530702e` |

### 历史试用版产物摘要（`0.5.9`）

Windows x64 本地构建，未做分发签名。安装包与本次验收文件逐字节一致。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.5.9-windows-x64-zh-CN.msi` | `81444d980de202ec005c419011c2e7b165ed9a93ba8022f7c36d0822bcded3ad` |
| `CareerSim-0.5.9-windows-x64-setup.exe` | `6c5990972881f3efd73ef9571d5b1225b92870b6cb18c3dd2d1073e5f9675164` |

### 历史试用版产物摘要（`0.5.8`）

Windows x64 本地构建，未做分发签名。安装包与本次验收文件逐字节一致。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.5.8-windows-x64-zh-CN.msi` | `e4bf7c77edafef45852a658e55d6ac3a466f49ac00d42b63d28eeccc496402af` |
| `CareerSim-0.5.8-windows-x64-setup.exe` | `fe0a387d9a6f91448cebc982ad5d0047a6f183dfdd72b12340dc6ed1738fb17f` |

### 历史试用版产物摘要（`0.5.7`）

Windows x64 本地构建，未做分发签名。安装包与本次验收文件逐字节一致。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.5.7-windows-x64-zh-CN.msi` | `c1acafdc19aeefc12af1967d04cd4a56b5040cbb9662a79b585e491b54f976fd` |
| `CareerSim-0.5.7-windows-x64-setup.exe` | `8d40e175f463f0d5f78b71a5c6f907aed92ba3a8de47c46506efd3dbdc95e628` |

### 历史试用版产物摘要（`0.5.6`）

Windows x64 本地构建，未做分发签名。安装包与本次验收文件逐字节一致。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.5.6-windows-x64-zh-CN.msi` | `0e36f69099e4ed3eafb4b96b07399756fcd4bdd3d9e301c774d61047f7cb5a73` |
| `CareerSim-0.5.6-windows-x64-setup.exe` | `1565d7094ff6638e5d7604929f2498ab6e459c691ed86f3990eae9dcf71894c0` |

### 历史试用版产物摘要（`0.5.5`）

Windows x64 本地构建，未做分发签名。安装包与本次验收文件逐字节一致。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.5.5-windows-x64-zh-CN.msi` | `16e3b8f8923a2d99ba5e1c8b642afcd1dd22af7aa906bc2103a07712c229670c` |
| `CareerSim-0.5.5-windows-x64-setup.exe` | `83f6d797629c9d75e98b9a16c04a62f7004cfb07977e4047d8e5b678436f4e6a` |

### 历史试用版产物摘要（`0.5.4`）

Windows x64 本地构建，未做分发签名。安装包与本次验收文件逐字节一致。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.5.4-windows-x64-zh-CN.msi` | `509884e77690fc019dea31659d38b39593ba68f64c7c36a62cae65cd82fb1e5e` |
| `CareerSim-0.5.4-windows-x64-setup.exe` | `b9147541e076e892409d0c245114a451363564163fa30bc4259cd40bb3a4d978` |

### 历史试用版产物摘要（`0.5.3`）

Windows x64 本地构建，未做分发签名。安装包与本次验收文件逐字节一致。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.5.3-windows-x64-zh-CN.msi` | `57070bc6e3b3a37c777f590f1c9e12d1faa0dedc49fefb2c1d194ddf435555a6` |
| `CareerSim-0.5.3-windows-x64-setup.exe` | `06f78aecf996aa543c23c8e5de5846ccff5dd584f0269abe13e25c7ef80e2459` |

### 历史试用版产物摘要（`0.5.2`）

Windows x64 本地构建，未做分发签名。安装包与本次验收文件逐字节一致。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.5.2-windows-x64-zh-CN.msi` | `01936ce6fb3ad55accc18f35b331160a0373fe48489db6fbbbf95473c9036852` |
| `CareerSim-0.5.2-windows-x64-setup.exe` | `6b3b4090eeebc96620f5b35fe4d670e8bc20d456f77be6cf485debbd9c4d69bf` |

### 历史试用版产物摘要（`0.5.1`）

Windows x64 本地构建，未做分发签名。安装包与本次验收文件逐字节一致。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.5.1-windows-x64-zh-CN.msi` | `a5195d49e520b910678f4ef55e291f59f8927b2f5a606b153d86e2d969d4c87d` |
| `CareerSim-0.5.1-windows-x64-setup.exe` | `c44193191fbf489fa76e2d18cf148aac6670640b74bc85667681f411492c4d55` |

### 历史试用版产物摘要（`0.5.0`）

Windows x64 本地构建，未做分发签名。安装包与本次验收文件逐字节一致。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.5.0-windows-x64-zh-CN.msi` | `cf85617184c3d1ea5def17858da25239d85b38026a659f6a9fd200d5f3bf8f04` |
| `CareerSim-0.5.0-windows-x64-setup.exe` | `a5e0ef51652b72f072691542740e9b6db9adaaf560250bcf9c50e0a8c45743e8` |

### 历史试用版产物摘要（`0.4.3`）

Windows x64 本地构建，未做分发签名。安装包与本次验收文件逐字节一致。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.4.3-windows-x64-zh-CN.msi` | `eee0f8f64c00b8837332338e1ca4d9517a9c1e2d5870d7aa4fedb783240b6f15` |
| `CareerSim-0.4.3-windows-x64-setup.exe` | `88bcd3bf62fb17eda8014e8db738a32b76a5bb653aff239c2f8e75aa1a18d3b3` |

### 历史试用版产物摘要（`0.4.2`）

Windows x64 本地构建，未做分发签名。安装包与本次验收文件逐字节一致。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.4.2-windows-x64-zh-CN.msi` | `9c70907bce3fe1b13232b9be11a3fe254e37beb6d3587ff1e36b62dcfd06c995` |
| `CareerSim-0.4.2-windows-x64-setup.exe` | `b753e7a80118343c4f5e4789733b6f185a066d97160b97935b5f3591d2259cad` |

### 历史试用版产物摘要（`0.4.1`）

Windows x64 本地构建，未做分发签名。安装包与本次验收文件逐字节一致。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.4.1-windows-x64-zh-CN.msi` | `4260c0a81b3e0fd295284e4c7b23a9649932270c2c5d6893412990a85a592c5b` |
| `CareerSim-0.4.1-windows-x64-setup.exe` | `1d667206c891f94663a0f8ebd423e1e1bba357a5625435fa4ef0fb5d4702e1b9` |

### 历史试用版产物摘要（`0.4.0`）

本机构建的 MSI、NSIS 均未进行发布签名。这里记录实际验收文件的摘要，重新构建或签名后需另行核对。

| 产物 | SHA-256 |
| --- | --- |
| `CareerSim-0.4.0-windows-x64-zh-CN.msi` | `f5826f0507f31a807c25aa54c59b2aaa6167efbfc6cd04e96574120379811906` |
| `CareerSim-0.4.0-windows-x64-setup.exe` | `24c6979e3df681813f442ae7be3613927944e19f76e2a5bb54ff14a33769e55b` |

### 历史桌面端产物摘要（`0.1.3`）

| 产物 | SHA-256 |
| --- | --- |
| `services/platform/packaging/dist/career-sim/career-sim.exe` | `f4fbd969c997673cd7b17954b68717083298c2c97774a5c18a99831bdf5f2085` |
| `apps/desktop/src-tauri/target/release/career-sim-desktop.exe` | `f6dac65109f3cd2a7e4f9debf16d131a16bae2f935e4171d1a50910bc966feac` |
| `apps/desktop/src-tauri/target/release/bundle/msi/AI 职业情境模拟与能力诊断平台_0.1.3_x64_zh-CN.msi` | `1233844e395f07306c5ce84350e2ffa5fa0c9106818d3bd3f5aed93c6994be7d` |
| `apps/desktop/src-tauri/target/release/bundle/nsis/AI 职业情境模拟与能力诊断平台_0.1.3_x64-setup.exe` | `0d88a006b003e9a47c35766efce823b1d6e56ef498158ba6b277f4c4a4fa1bd7` |

GitHub 上的安装包使用简短文件名。文件内容与上表对应的 MSI、NSIS 相同，下载后可对照同页的 `SHA256SUMS.txt`。桌面程序在制作不同安装包时会写入安装类型，因此独立可执行文件的摘要不用于验证安装包。

## 3. v0.1.1 文字稳定化源码范围

- 报告、成长与个人导出复用冻结量规的 0–100 行为加权公式；成长使用 `measuredAt`，以完整冻结身份摘要分组，排除 partial、脚本降级及已删除训练。
- 报告与已加载历史记录生成真实 JSON 下载；呈现保存中、取消、失败与成功，未实现的专项训练诚实禁用。
- 证据从实际作答取得，按句段局部 Unicode code-point 偏移校验并支持多条证据、定位与示范表达。
- 评分终态失败可重试原快照，重试恢复轮询；连续网络错误提供恢复入口。
- 手机导航断点、抽屉焦点、Tab 限制、Escape 与返回焦点已实现。
- Worker 在业务副作用事务内重新核验主体、会话、租约与 generation；评分终态失败撤销其余活跃评分作业。
- 账号/会话清除作业实际删除活跃数据库关联数据，完成回执与审计同事务提交。
- 经认证 API 的幂等作用域、TTL、冲突、重放与 revision 保护采用事务锁；业务、入队与回执原子提交。
- 契约校验器开始校验 `$ref` 响应示例；Windows 静态导出页面分段路径回退及精确小数 Schema 校验已修正。

### 后续增量（已有源码，尚未纳入 v0.1.1 稳定化记录）

- BYOK 多槽位配置（`actor / judge / asr`）、凭据管理、`ProviderResolver` 运行时解析及 OpenAI 兼容 Actor / Judge / ASR 适配器与声学辅助指标链路。
- 数据库迁移新增 `0004_byok_connections`、`0005_snapshot_release_content`、`0006_byok_multi_slot` 与 `0007_controlled_mode`；数据库迁移 head 因此为 `0007`。
- 多内容包加载及 18 题内容库（`I01–I06, C01-v4, C02–C06, P01–P06`）已入库发布并通过 Form A/B 18 指标覆盖门禁；仍使用模拟/待审定量规锚点，不能宣称专家审定或实证效度结论。

## 4. v0.1.1 历史验收记录

以下各项均来自旧基线。0.1.2 请查阅[测试包验收记录](docs/修复与验收-0.1.2.md)。

| 检查 / 证据 | 状态与范围 |
| --- | --- |
| v0.1.1 稳定化自动化记录 | 见 [稳定化验收记录](qa/STABILIZATION-v0.1.1.md)；记录的是该次源码基线的历史结果 |
| 当前清单关键输入 SHA-256 | 本次已计算表中 6 个 lock/契约/内容文件摘要 |
| 迁移与模型表数量 | 本次静态核对到迁移 head `0007`，模型声明 27 张表；已通过 C01-v4 与受控施测迁移门禁 |
| 当前源码静态质量门 | 契约 40 项检查通过；内容校验 18 题×9 组合成样例、Form A/B 18 指标覆盖与 230 条负例通过；前端 lint/TypeScript/130 对主题对比度/静态构建通过；后端 Ruff、mypy（71 个源文件）通过；Tauri `cargo check --locked --offline` 通过（仅源码检查） |
| 全量后端回归 | `qa/run_postgres_checks.py -ra` 使用临时 PostgreSQL，**706 passed、0 skipped、0 failed**，326.31 秒；临时数据库正常停止 |
| BYOK 与迁移定向回归 | `198 passed, 7 skipped`；用 `uv run --no-project --with 'jsonschema>=4.21'` 补齐可选 Schema 依赖；7 项 PG-only 用例因本机数据库不可用而跳过；全量临时 PG 回归另行覆盖完整套件 |
| 安装包 / 后端冻结产物 | 已执行 `build.py --clean` 重建 `dist/career-sim/`（195.1 MiB，含 `content/` 18 题、`contracts/`、`migrations/0001..0007` 与 PG 16.4），并通过 `verify_desktop_supervisor.py --exe` 与 `desktop:build` 生成 `0.1.1` `career-sim-desktop.exe`、`.msi`（78.56 MiB）及 `-setup.exe`（52.67 MiB） |
| 真实模型、语音、专家审核、研究 | 已通过本地 OpenAI 兼容模拟桩覆盖多槽位 Actor/Judge/ASR 与声学指标后端验证；外部真实供应商密钥联调、专家审核与 60 人实证研究不在本基线范围内 |

自动化测试通过不等同于完整浏览器、Tauri 原生交互或生产验收。活跃数据库清理不追回用户下载文件、备份或外部供应商副本；完整真实外发同意撤回生命周期仍未验收。

## 5. 变更登记

| 日期 | 版本 | 说明 |
| --- | --- | --- |
| 2026-12-27 | 0.8.0 | 普通练习区分角色反应和重复冒犯，支持根据正反证据评分、按轮改写和复练原话对照。云评审更新至 rev-v5。 |
| 2026-12-26 | 0.7.2 | 增至 22 题，按角色、维度和行为联合筛选。云评审升级到 rev-v3，保留旧版报告。修正复练日期和报告失败后的任务恢复 |
| 2026-12-26 | 0.7.1 | 云评审 rev-v2 加入跨轮更正核对，支持同指标跨题原话对照 |
| 2026-12-26 | 0.7.0 | 本机目标、草稿与可选的岗位 AI 追问，数据库迁移至 0008 |
| 2026-12-26 | 0.6.9 | 分开交互与评审队列，增加报告通知、启动分段计时、失败恢复与云服务模拟测试 |
| 2026-12-26 | 0.6.8 | 隔离云评审协议，改进跨端口偏好和中文目录处理，修复 ICC 临界值 |
| 2026-12-26 | 0.6.7 | Windows 首选端口整段不可用时自动切换、显式中文数据路径兼容、ChatGPT 套餐回环代理与虚拟网卡适配、AI 评审指标编号校验 |
| 2026-12-26 | 0.6.6 | 修复 ChatGPT 套餐的 HTTP 错误识别、用量查询中断提示与超时处理，修复缺测雷达图和筛选提示，增补离线作答盲评和批次核对 |
| 2026-12-26 | 0.6.5 | 云端角色回复、整场评分和改写复评区分余额、用量、授权及模型请求失败，逐轮保留预设话术原因 |
| 2026-12-26 | 0.6.4 | 修正模拟评语误报和交付行动漏判，试用表分别核对 DeepSeek API 和 ChatGPT 订阅 |
| 2026-12-26 | 0.6.3 | 修正 Windows 纯文本朗读，补充同一指标的反馈对照和两轮专家审阅核对 |
| 2026-12-26 | 0.6.2 | 复评前核对本轮题面和新稿，直连与兼容服务明确区分，复评来源不符时隐藏反馈 |
| 2026-12-26 | 0.6.1 | 逐轮记录 DeepSeek 服务来源，核对结构化回复，处理套餐未完成事件，空账号查询不创建文件 |
| 2026-12-26 | 0.6.0 | 成长曲线按同一指标核对两次原话、角色与评语，支持就地改写，统一时间显示 |
| 2026-12-26 | 0.5.9 | 云端角色追问、评审归因与改写核对，区分更新时间和交付承诺 |
| 2026-12-26 | 0.5.8 | 开练服务预览、派发前核对、配置切换与原答恢复 |
| 2026-12-26 | 0.5.7 | DeepSeek API 预设、订阅切换提示、单份报告读取与成长分页 |
| 2026-12-25 | 0.5.6 | 评分进度、回复来源、评语核对与本机评审候选改进 |
| 2026-12-25 | 0.5.5 | 本机评审极端分歧暂缓评分、分级提示、对方视角引文筛选与旧版回读 |
| 2026-12-25 | 0.5.4 | 本机按指标筛选引文、提前交卷复验、成长建议按评审口径分组与研究引文核对 |
| 2026-12-25 | 0.5.3 | 同分摘要、复述识别、时间核对和本机模型追问与收尾 |
| 2026-12-25 | 0.5.2 | 本机评审逐项选证、反馈时长核对、离线低表现识别、原答与新稿对照、试用记录扩展 |
| 2026-12-25 | 0.5.1 | 首轮引文和低表现优化、岗位贡献归属、启动诊断摘要、本机模型实测、分版本试用记录 |
| 2026-12-25 | 0.5.0 | 普通练习可确认单项新稿复评，优化演示评分与专项轮换，补充套餐用量提示与分版验收 |
| 2026-12-25 | 0.4.3 | 按指标匹配复练题目，保留简历紧邻量化成果，将改写与本轮点评关联，优化会话摘要及历史分页 |
| 2026-12-25 | 0.4.2 | 研究回执按当前同意状态导出，验证删除和授权撤回后的备份恢复 |
| 2026-12-25 | 0.4.1 | 修复中文安装路径变更后本地服务启动失败，按逐轮记录核对角色来源并区分提交时的评审 |
| 2026-12-25 | 0.4.0 | 增加本机字幕预览、静音停录、训练中心和同组对照，修正普通模式的题库案例归因 |
| 2026-12-25 | 0.3.0 | 本地读取简历、对照岗位原文、按要求进行两轮专项演练 |
| 2026-12-25 | 0.2.0 | 根据作答细节追问、逐轮复盘和改写对照 |
| 2026-12-25 | 0.1.5 | 启动分阶段提示、草稿保护、研究资格说明与套餐连接自检 |
| 2026-12-25 | 0.1.4 | 本地账号接入 ChatGPT 授权和模型来源展示 |
| 2026-12-25 | 0.1.2 | 桌面启动互斥与服务归属校验、先给题再作答、桌面演示按证据评分、成长与正式研究分组、语音任务隔离、依赖锁同步。已构建 Windows x64 MSI 测试包。 |
| 2026-12-01 | 0.1.1 | 完成 M7 Phase 2 Tier 5 白盒对抗性加固第 3 轮收口（`submit_session` 与 `_aggregate_session_acoustic` 严格限定 `Turn.state == COMPLETE`、`confirmed_answers` 排除 `DISCARDED`/`FAILED` 并仅对重试中的 `ActorTurnHandler` 自身轮次保留作答、`create_text_turn`/`create_voice_turn`/`submit_session` 与 `session_rules.allowed_actions`/Mock `db.ts` 均阻断未放弃的 `FAILED` 轮次并发或提前提交、解除 `_redact_pii_text`/`redactPiiText` 的 32 轮上限以完整脱敏任意链式路径，补充 `test_tier5_adversarial.py` 与前端/Mock 回归测试并重建冻结后端与 Windows `.exe`/`.msi`/`-setup.exe` 安装包）；迁移 head `0007` |
| 2026-12-01 | 0.1.1 | 完成 M7 Phase 2 Tier 5 白盒对抗性加固第 2 轮收口（过滤已放弃轮次的 `STUDENT_CONFIRMED` 作答与声学辅助指标并取消挂起 `training.actor_turn` 作业、对齐非授权失败轮次的 `allowedActions`/`VoiceTurnPanel` 恢复界面与授权重试预填、修复 `AsrTranscribeHandler` 缺失 `AudioStaging` 卡死在 `ASR_PENDING`、迭代脱敏嵌套 POSIX/Windows 用户路径，补充 `test_tier5_adversarial.py` 与前端/Mock 回归测试并重建冻结后端与 Windows `.exe`/`.msi`/`-setup.exe` 安装包）；迁移 head `0007` |
| 2026-12-01 | 0.1.1 | 完成 M7 Phase 2 Tier 5 白盒对抗性加固（修复废弃轮次计数/`recentTurns` 过滤、Worker `resolve_asr`/`resolve_actor`/`CONSENT_REJECTED` 终态处理与音频清理、回执导出的 PII 脱敏与 RFC 8785 JCS 规范化对齐、盲评必需指标空值处理、并发注册 `409 HANDLE_TAKEN` 及 `_encode_multipart` 头注入防护），集成 `test_tier5_adversarial.py` 回归测试并重建冻结后端与 Windows `.exe`/`.msi`/`-setup.exe` 安装包；迁移 head `0007` |
| 2026-11-30 | 0.1.1 | 完成 M6 非 ASCII `%LOCALAPPDATA%` 自动回退（`main.rs` + `supervisor.py` + `/account` 提示）、PG `icacls`/崩溃恢复、PyInstaller 18 题与 `0001..0007` 同步构建、`check-backend-freshness.mjs` 构建前新鲜度门禁及 Windows `0.1.1` `.msi`/`-setup.exe` 安装包构建；迁移 head `0007` |
| 2026-11-30 | 0.1.1 | 完成 M5.1 受控施测模式、迁移 `0007_controlled_mode`、`research-receipt.v1` 契约与单/批量脱敏研究回执导出端点；迁移 head `0007`，未重建安装包 |
| 2026-11-30 | 0.1.1 | 完成 M3.1「4 + 14」18 题内容库（`I01–I06, C01-v4, C02–C06, P01–P06`）及 162 组样例发布，新增 Form A/B 18 指标主路径覆盖校验与单测；当时迁移基线为 `0006`，未改应用行为、未重建安装包 |
| 2026-11-25 | 0.1.1 | 刷新源码输入基线；契约/内容/前后端静态质量门及 Tauri 源码检查通过；BYOK/SQLite 迁移定向回归 198 passed、7 项 PG-only 用例在本地库不可用时跳过；全量临时 PostgreSQL 后端回归 706 passed、0 skipped；未改应用行为、未重建安装包 |
| 2026-11-24 | 0.1.1 | 文字稳定化源码、真实 PG 竞态/清理与 HTTP 回归、契约/类型/构建收口；未发布安装包 |
| 2026-11-22～23 | 0.1.0 | P0 文字纵切；旧联调与部署记录保留于 qa/，不作为当前源码验收证明 |
