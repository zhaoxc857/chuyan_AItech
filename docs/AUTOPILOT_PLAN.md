# 自动推进任务计划（多泳道并发模式）

> 更新时间：2026-11-27T01:36:12+00:00；最新推进泳道：`qa-research`（已验证并写回）

| 泳道 ID | 负责模块 | 允许目录 | 状态 | 已写回步数 | 最新摘要 |
| --- | --- | --- | --- | --- | --- |
| `backend-byok` | 后端与 BYOK 真实模型链路 | `services/platform` | running | 19 | 已收口 BYOK 连接测试的 JSON 重复字段拒收边界，新增 12 项离线回归；224 项定向测试、1420 项核心测试、mypy、Ruff 和空白检查全部通过。整体泳道仍有真实 Actor/Judge 接入及生命周期验收工作未完成。 |
| `frontend-desktop` | 前端界面与 Tauri 桌面交互 | `apps/desktop` | running | 43 | 已完成旧响应误清除新身份 CSRF 缓存的代次防护，新增 20 项离线回归；完整门禁、既有 BYOK 浏览器回归及最终收尾检查通过。整体泳道尚未完成。 |
| `content-pipeline` | 情境任务包与评分量表内容 | `content` | running | 32 | 已收口“observed 预期证据的已解析 segmentId 格式”小步：专项 9 项、全部 content 测试 242 项、230 条 CLI 负例及 golden 比对全部通过。整体泳道尚未全部验收，立即交接，不继续扩展。 |
| `qa-research` | 联合验收护栏与研究分析工具 | `qa, research` | continue | 46 | 完成提交前会话 GET 断连后的 QA 资源清理修复，新增 3 个测试方法、18 个子场景；终态回归通过，仅修改 qa/、research/ 内四个文件。整体泳道尚未全部验收，交由调度器续接。 |
