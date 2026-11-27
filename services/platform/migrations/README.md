# migrations/

Alembic 迁移。`env.py` 从 `PLATFORM_DATABASE_URL` 读连接串（口令不进仓库），
`target_metadata` 指向 `career_sim.domain.models.Base.metadata` —— **schema 唯一真源**。

| 版本 | 内容 |
| --- | --- |
| `0001_initial.py` | docs/domain-and-api.md §3 全部 27 张表、唯一约束与部分唯一索引 |

约定：

1. 迁移**可重复执行**：`alembic upgrade head` 在已到 head 时是 no-op；
   初始迁移用 `checkfirst=True`，重复执行不会报 "already exists"。
2. 兼容迁移尽量先加后切；应用回退需验证与当前表兼容，不能为回滚丢掉真实作答
   （docs/delivery-and-study.md §2）。
3. 新迁移必须先在临时库演练，DB 备份与版本摘要随发布记录。
4. 生成新迁移：`alembic revision -m "..."`，手写内容而非盲目 autogenerate
   （内容表含 jsonb，autogenerate 会漏判语义变化）。
5. **`alembic.ini` 与 `script.py.mako` 必须保持纯 ASCII**：Alembic 用本地 locale
   编码读 ini（中文 Windows 上是 GBK），任何非 ASCII 字节都会让 `alembic`
   直接崩在 `UnicodeDecodeError`。要写说明就用英文，或放在本 README 里。

本机实测（2026-11-21，Windows + Python 3.12 + SQLite 冒烟库）：
`alembic upgrade head` 连续两次 → 第二次 no-op；`alembic current` 输出
`0001 (head)`；库中 27 张表全部建成，无缺失、无多余。
