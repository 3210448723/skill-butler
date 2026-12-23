# 本机存量扁平技能盘点溯源与“扁平化 ⇄ 组织化”双向转换规程

## 适用场景与核心铁律

当用户希望扫描本机已安装的平铺 Skill、溯源第三方 Skill 的公开仓库链接、聚合原本属于同一公开仓库或存在协同关系的关联技能，或在“传统扁平化目录形态（Flat Mode）”与“管家组织化形态（Organized Mode）”之间相互无损切换时执行本规程。

- **宿主自带原生技能绝对只读**：扫描器自动识别宿主 `.system/`、`builtin/skills/` 等原生技能并标记 `readonly_preserve`，在任何正逆向转换中分毫不动。
- **不直接销毁任何原文件**：正向转换为组织化形态时，所有被收敛替换的原平铺实体均移入 `~/.skill-butler/backups/<tx-id>/` 事务备份区，随时可一键字节级原样回滚。
- **高危转换双门禁**：`organize`、`flatten` 与 `rollback` 全部强制支持 `--dry-run` 预览与 `--confirm` 人工二次确认。

## 存量扁平技能盘点、仓库溯源与关联聚类

执行纯只读盘点指令：

```bash
python ~/.skill-butler/butler/scripts/migrate_mgr.py --json discover --out migration_inventory.json
# 若本地部分第三方技能缺少仓库元数据，可按需附加 --probe-remote 检索 GitHub 公开同名仓库候选
```

探测引擎自动完成四维识别与聚合，向用户输出以下核心结论：
- **三类身份定性**：
  - `host_builtins_readonly`：宿主 Agent 自带原生技能（只读保留，不参与搬迁）；
  - `third_party`：第三方外部技能（通过本地 `.git/config`、指向父仓的软链/Junction、同目录整仓克隆子技能比对、溯源锁文件 `*provenance*.json / .skill-lock.json` 以及文档内自指仓库 URL 打分器自动提取 `repo_url`，剔除无关依赖库链接）；
  - `local_authored`：本机自研或个人定制技能（如含脚手架标记且无外部公开源的个人工作流技能）。
- **四重关联与同源套件发现**：
  - `co_repo_suite_clusters`：识别**原本就来自同一个公开多技能仓库却被平铺拆散**的技能集合，强烈建议用户让其收敛为 `suites/<suite-id>` 自成一类纳管；
  - `shared_asset_dependency_clusters`：识别共同通过相对路径（如 `../shared-references/`）依赖同一底层资源目录的关联组；
  - `related_skill_families`：通过跨技能正文编排调用与互斥边界互指图（连通分量）识别原本协同配套的同门技能家族；
  - `cross_agent_duplicates`：识别散落在不同 Agent 扫描目录中的同名同哈希冗余拷贝（转换时自动合并去重）。

## 正向转换：扁平化形态转为组织化形态

- **生成可编辑蓝图**：
  ```bash
  python ~/.skill-butler/butler/scripts/migrate_mgr.py --json generate-plan --out migration_plan.json
  ```
  引导用户审阅并可按需微调 `migration_plan.json` 中的套件划分、多级分类路径、补充的 `repo_url` 以及希望设为 `always_on` / `pinned` 的常驻技能。
- **预览与确认执行**：
  ```bash
  # 先预览完整受影响路径与收敛去重明细
  python ~/.skill-butler/butler/scripts/migrate_mgr.py --json organize --plan migration_plan.json --dry-run
  # 获用户明确批准后执行转换
  python ~/.skill-butler/butler/scripts/migrate_mgr.py --json organize --plan migration_plan.json --confirm
  ```

## 逆向转换：组织化形态转为扁平化形态

提供两种颗粒度与语义互补的逆向回切方式：

### 通用扁平化导出与无管家原生回切

可将全部（`all`）、指定套件（`suite:<id>`）、指定多级分类（`category:<prefix>`）或指定技能列表（`skills:a,b`）的组织化技能重新铺平到目标 Agent 目录（包含在组织化期间新安装或魔改过的技能）：

```bash
# 先预览将被铺平落盘的目录与自动补齐的共享依赖目录（如 shared-references）
python ~/.skill-butler/butler/scripts/migrate_mgr.py --json flatten --scope all --mode copy --unmount-butler --dry-run
# 用户确认后落盘独立物理目录并摘除管家软链，彻底切回纯原生扁平模式
python ~/.skill-butler/butler/scripts/migrate_mgr.py --json flatten --scope all --mode copy --unmount-butler --confirm
```

- `--mode copy`：输出纯独立物理文件夹并自动在同级物化套件所需的 `shared-references` 等共享目录，彻底脱离控制面软链依赖；
- `--mode symlink`：在目标 Agent 目录批量铺平软链，底层仍指向 `vault/`。

### 迁移事务字节级原样回滚

若希望将某次 `organize` 正向迁移**百分之百还原回迁移前的历史现场**（含原先的整仓 `.git` 目录、历史 Junction 及跨端重复副本）：

```bash
python ~/.skill-butler/butler/scripts/migrate_mgr.py --json rollback --tx latest --dry-run
python ~/.skill-butler/butler/scripts/migrate_mgr.py --json rollback --tx latest --confirm
```
