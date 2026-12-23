# 上游更新、三方冲突分析与四选一裁决标准作业程序

## 适用场景与零静默覆盖铁律

当用户触发“检查/更新某个或某批受管 Skill”，或引入同源新版本仓库时执行本规程（下文中 `<butler_dir>` 指当前所读 `SKILL.md` 所在的物理目录）。

- **零静默覆盖不变量**：任何处于 `locally_modified` 状态的技能，或磁盘实时哈希与台账 `local_hash` 不一致（存在未追认手工漂移）的技能，**绝对禁止自动覆盖**。
- **高危覆盖门禁**：若用户选择放弃本地魔改接受上游覆盖，必须先执行 `--dry-run` 展示将丢失的本地补丁与修改原因，获得显式二次确认后方可附加 `--confirm` 落盘。

## 更新预检与三级分流

先将上游新版目录传入暂存更新检疫命令：

```bash
python "<butler_dir>/scripts/butler_cli.py" --json stage-update "<skill_id>" "<上游新版路径>"
```

根据返回的 `status` 严格分流：

- `blocked_unreconciled_drift`（退出码 `2`）：检测到用户曾绕过管家手工改过文件且尚未留痕！**立即中止更新**，转入 `sop-modify-patch.md` 引导用户先用 `record-mod --by manual_drift_reconciled` 补录修改原因，再重新执行 `stage-update`。
- `skipped_local_fork`：该技能此前已转为独立自研（`local_fork`），默认跳过上游同步（保留 `origin_skill_id` 供用户有需要时加 `--force` 手动参考比对）。
- `up_to_date`：上游哈希未变，无需更新。
- `fast_forward_ready`：本地无任何魔改，可直接安全快进更新：
  ```bash
  python "<butler_dir>/scripts/butler_cli.py" --json apply-update "<skill_id>" --strategy fast_forward
  ```
- `conflict_requires_decision`：技能处于 `locally_modified` 状态，自动阻断覆盖并进入下述三方冲突裁决流。

## 已魔改技能的三方冲突展示与四选一裁决

### 提取三方差异上下文

`stage-update` 已内嵌 `three_way_report`（亦可单独运行 `butler_cli.py three-way "<skill_id>"`），报告将文件变更精准划分为四类：
- `upstream_only_changed`：仅上游新版改动、本地未碰的文件（可无损合入）；
- `local_only_changed`：仅本地魔改、上游未动的文件（可无损保留）；
- `both_changed_identically`：双方做了完全一致的改动；
- `overlapping_conflicts`：双方同时修改了同一文件的不同内容或发生修改-删除冲突（附带 `conflict_type`、`base->local` 与 `base->upstream` 的 Unified Diff 及本地魔改 `reason`）。

### 向用户呈现四选一决策分支

向用户简明汇报：**① 上游新版改了什么；② 您当初本地魔改的原因（`reason`）是什么；③ 哪些文件存在重叠冲突**，并提供以下四个选项由用户拍板：

- **选项一（推荐）：AI 辅助三方合并（`merged`）**
  - 先用 `--prepare-draft "<临时草稿目录>"` 自动基于上游新版生成携带全部非冲突本地改动的基础草稿：
    ```bash
    python "<butler_dir>/scripts/butler_cli.py" --json three-way "<skill_id>" --prepare-draft "<草稿目录>"
    ```
  - 结合 `local_modification_reason` 将本地定制意图融合进草稿中的 `overlapping_conflicts` 文件。
  - **必须先预览确认**：执行 `butler_cli.py apply-update "<skill_id>" --strategy merged --merged-dir "<草稿目录>" --dry-run` 向用户展示合并后的最终差异预览；用户确认无误后，再附加 `--confirm` 正式落盘（脚本将自动把 `base.snapshot` 刷新为本次上游新版，并重新生成相对于新上游的干净 `local.patch`）。
- **选项二：放弃魔改，接受上游覆盖（`accept_upstream`）**
  - 高危破坏性操作！先运行 `butler_cli.py apply-update "<skill_id>" --strategy accept_upstream --dry-run` 展示将被销毁的补丁路径与原魔改原因；获用户二次确认后附加 `--confirm` 执行覆盖并清理留痕。
- **选项三：跳过更新，保留本地版本（`keep_local`）**
  - 运行 `butler_cli.py apply-update "<skill_id>" --strategy keep_local`，清理暂存目录并在台账记录已跳过的上游哈希，本地目录分毫不动。
- **选项四：转为独立自研并保留原技能血缘（`fork`）**
  - 运行 `butler_cli.py apply-update "<skill_id>" --strategy fork`，将 `source_type` 转为 `local_fork`，在 `origin_skill_id` 中固化原技能溯源血缘，清理上游补丁绑定，此后不再受上游更新打扰。
