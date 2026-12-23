---
name: skill-butler
description: 本地 Skill 总管家与路由代理。需检索垂直领域 Skill，或盘点存量、扁平与组织化互转、安装归类、管理套件、修改、更新、置顶、停用 Skill 时触发。
---

# Skill Butler

隔离库 `~/.skill-butler/` 唯一代理（脚本在 `butler/scripts/`，手册在 `butler/references/`）。

## 渐进路由

- 读 `ledger/INDEX.md` 定位 `suite:<id>` 或多级类目。
- 调 `ledger_ops.py browse <目标>` 或 `search "<词>"`；禁同载多个正文。
- 同簇多路线时，一句话列 `routing_hint` 附推荐理由请用户选择，再调 `record-use <id>` 读正文。

## 管理 SOP

- 盘点互转：`sop-discover-convert.md`。
- 安装归类：`sop-install-classify.md`（禁直写扫描区或改内置项）。
- 魔改更新：`sop-modify-patch.md`、`sop-update-conflict.md`（禁静默覆盖）。
- 门禁：挂载用 `mount_mgr.py`；转换/销毁/覆盖须 `--dry-run` 加确认。
