# 本地魔改、元技能调优保护与漂移追认标准作业程序

## 适用场景与核心红线

当用户要求修改任何已纳管 Skill 的提示词、脚本或配置，或调用优化类元技能（如 `meta-optimize`、`meta-apply`）打补丁，或在巡检/更新前发现磁盘哈希漂移（Drift）时执行本规程。

- **允许魔改、强制留痕**：用户拥有对任何第三方受管 Skill 的完全定制权，但每一次修改都必须有**干净的基准快照（`base.snapshot`）**、**确定性补丁（`local.patch`）**与**人类可读的修改意图（`modifications.yaml` 中的 `reason`）**。
- **宿主内置原生技能不可改红线**：位于宿主 `.system/` 或 `builtin/` 下的原生技能属于只读保护资产，绝不允许直接修改；如需定制其行为，应复制核心思路另行创建带自定义命名空间的独立自研技能入库。

## 受控魔改标准三步法

### 前置锁定基准快照

在对 `vault/` 内目标外部技能做任何文件写操作（包括手工编辑、Agent 编辑或运行 `meta-apply` 等元技能写入补丁）**之前**，必须先执行快照命令：

```bash
python ~/.skill-butler/butler/scripts/diff_engine.py --json snapshot "<skill_id>"
```

- 该命令具有幂等保护：若 `patches/<skill_id>/base.snapshot/` 已存在，脚本会自动保留**首次修改前的原始上游基准**而不覆盖，确保多次连续微调后依然能生成相对于原版上游的完整累积补丁。

### 执行精准修改

按用户需求在 `vault_path` 对应目录下完成文件编辑与本地验证。

### 生成补丁与语义留痕

修改完成后，严禁手工编辑 `registry.json` 或 `modifications.yaml`，必须调用确定性登记指令：

```bash
python ~/.skill-butler/butler/scripts/diff_engine.py --json record-mod "<skill_id>" \
  --reason "<用一句话清晰概括修改目的与环境背景，供未来上游更新三方合并时参考>" \
  --by user_via_agent
```

脚本将自动计算与 `base.snapshot` 的 Unified Diff 写入 `local.patch`，原子更新 `modifications.yaml`，将台账 `status` 设为 `locally_modified`（同时完整保留原有的 `always_on / pinned` 挂载属性），并刷新渐进式视图。

## 手工配置漂移检测与追认兜底

当用户曾在编辑器中直接打开 `vault/` 目录手工改了文件而未通知管家时：

- **自动捕获**：执行 `python ~/.skill-butler/butler/scripts/ledger_ops.py --json check-drift`。若 `drifted_count > 0`，立即定位发生漂移的 `skill_id`。
- **补录追认**：向用户简要确认修改意图（一句话 `reason`），然后执行：

```bash
python ~/.skill-butler/butler/scripts/diff_engine.py --json record-mod "<skill_id>" \
  --by manual_drift_reconciled \
  --reason "<用户补充的手工修改原因>"
# 若本地 sources/ 中恰好留有该技能的干净上游原版目录，可附加 --baseline-dir "<干净原版路径>" 补齐精确基准快照
```

追认完成后，台账 `local_hash` 与磁盘实时状态重新对齐，并正式进入受保护的 `locally_modified` 状态，后续上游更新绝不会静默冲掉用户心血。
