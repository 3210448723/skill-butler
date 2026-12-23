# 本机存量扁平技能盘点溯源、分步交互整理与双向无损转换规程

## 适用场景与核心铁律

当用户要求整理本机已安装的平铺 Skill、溯源第三方公开仓库链接、聚合原本同属一个公开仓库或存在协同关系的关联技能，或在“传统扁平形态（Flat Mode）”与“管家组织化形态（Organized Mode）”之间无损互转时，**严格按本规程执行，切勿凭空跳步或一股脑黑盒执行**。

- **冷启动脚本定位原则**：若 `~/.skill-butler` 尚未初始化，直接以当前所读取 `SKILL.md` 同级的 `scripts/butler_cli.py` 执行 `doctor` 与只读 `discover`，**未经用户确认不得擅自改动任何宿主目录**。
- **宿主自带原生技能绝对只读**：位于 `.system/`、`.builtin/` 或宿主 `builtin/skills/` 下的原生技能已经过宿主专门调优，标记为 `readonly_preserve`，在任何正逆向转换中分毫不动，且严禁挂载同名外部软链遮蔽。
- **严禁手工拼接大型 JSON**：修改迁移计划必须通过确定性子命令 `update-plan` 完成，严禁由 LLM 手工改写百行以上的 `migration_plan.json`。
- **事务备份与高危双门禁**：`organize`、`flatten` 与 `rollback` 全部强制先跑 `--dry-run` 预览完整路径，获用户显式批准后才附加 `--confirm` 执行；原平铺文件全部移入 `backups/<tx-id>/` 事务包，确保随时可字节级回滚。

---

## 五步渐进式交互整理工作流

面对数十至上百个存量技能时，禁止一次性把原始 JSON 甩给用户，必须先完成只读盘点，再按以下五个清晰议题与用户分步讨论拍板：

### 第一步：环境诊断、只读全量取证与受管范围对齐

先在只读模式下运行健康诊断与全量溯源盘点（对缺少本地仓库线索的技能可附加 `--probe-remote` 检索 GitHub 同名公开仓候选）：

```bash
python <butler_dir>/scripts/butler_cli.py --json doctor
python <butler_dir>/scripts/butler_cli.py --json discover --probe-remote --out migration_inventory.json
```

向用户汇报盘点全貌并与用户确认**第一轮基础边界**：
- 控制面正式落盘路径（默认 `~/.skill-butler` 或 `config/local.yaml` 中配置的路径）；
- 拟纳管的宿主 Agent 目录列表（确认只读保留的 `host_builtins_readonly` 清单与 `cross_agent_duplicates` 跨端重复拷贝去重策略）；
- 多宿主默认共享同一套常驻配置，询问是否有某个宿主需要单独 DIY 差异化。

### 第二步：同源公开仓库拆散套件收敛与平行变体筛选

围绕 `co_repo_suite_clusters`（原本同属一个公开仓库却被平铺拆散的技能群）、`shared_asset_dependency_clusters`（如共同依赖 `../shared-references/` 的技能群）与 `nested_suite_repos`（混在扫描区的整仓克隆）展开确认：
- **优先建议自成一类**：凡自带分类体系或同属一个多技能集合仓库的资产，强烈建议收敛为 `suites/<suite-id>` 一等公民成套纳管，完整保留其内部工作流协同与共享引用目录。
- **套件主变体筛选（Suite Variant Filter）**：若某套件 `has_parallel_variants: true`（同时存在如 `skills`、`skills-codex` 等多套平行宿主目录），提示用户**仅选择一个主干变体**激活入 `catalog.json`，其余变体留存 `sources/<suite-id>/` 备查（或询问是否为特定 Agent 绑定对应宿主变体）。

### 第三步：协同互指家族、未追踪来源定性与多级分类语义校准

生成初始蓝图后，Agent **必须主动承担语义校准职责**（绝不盲信词元启发式粗排）：

```bash
python <butler_dir>/scripts/butler_cli.py --json generate-plan --out migration_plan.json
```

- **协同家族归属决策**：对 `related_skill_families`（通过正文编排调用或互斥边界互指识别出的同门技能组，如个人求职面试系列或科研评测系列），询问用户倾向于**合并为一个自研套件（`--form-suite`）**，还是保持**独立单技能按规范三级类目存放**。
- **未追踪来源定性**：列出 `third_party_or_local_untracked` 技能（展示 `--probe-remote` 候选链接），请用户确认为 `local_authored` 自研或补充公开/私有仓库 URL。
- **LLM 语义复核三级分类与 30+ 裂变检查**：Agent 必须读取 `config/taxonomy.yaml`，逐一核查所有独立技能（及套件默认映射）的 `category` 是否准确贴合十大通用领域的预设三级节点；若脚本词元粗排有偏差，立即用 `update-plan --set-category` 修正后再呈交用户确认。若任一分类节点直属技能达 `30+`，主动建议通过 `add-category` 动态裂变新子类。

### 第四步：弃用项处理、跨源相似技能簇消歧与双轨常驻遴选

- **弃用项与跨源相似簇治理**：
  - 检查 `deprecated_candidates`（描述中声明 `DEPRECATED` 或已被新技能替代的旧技能），建议标记 `role=deprecated`（指向新技能）或入库后直接归档；
  - 检查 `similarity_clusters`（跨套件或独立技能间功能高度重叠的技能组，如多套论文撰写、简历生成、代码审查路线），与用户确认 `conflict_group`、首选主力（`primary`）及一句话适用边界（`routing_hint`），确保日后路由命中该簇时能触发**“一句话展示各自 `routing_hint` 并附推荐理由请用户选择”**。
- **双轨常驻克制遴选**：
  - `always_on`（**横切全流程守卫型**）：仅推荐融入 Agent 规划、编码、写作各阶段被动生效的全局纪律/规约技能（必填常驻理由，在 `audit` 中永久豁免冷门降级）；
  - `pinned`（**阶段高频工具型**）：当前周期极高频调用的少量垂直技能（建议全局 $\le 5$）；
  - 其余 90%+ 场景专用技能一律保持 `on_demand` 物理隔离。

所有讨论敲定的微调统一通过确定性命令写回计划：

```bash
python <butler_dir>/scripts/butler_cli.py --json update-plan --plan migration_plan.json \
  --set-category "<skill_id>=<L1/L2/L3>" \
  --set-residency "<skill_id>=always_on:<常驻理由>" \
  --set-repo "<skill_id>=<repo_url_or_local_authored>" \
  --set-cluster "<skill_id>=<group>|<primary|specialized|deprecated>|<routing_hint>|[superseded_by]" \
  --form-suite "<suite_id>:<标题>:<id1,id2,...>:<默认类目>"
```

### 第五步：变更全貌预览、二次确认执行与健康验收

```bash
# 先执行零写入预览，向用户完整展示套件收敛、分类落点、去重项与常驻软链清单
python <butler_dir>/scripts/butler_cli.py --json organize --plan migration_plan.json --dry-run

# 获用户明确回复确认后正式执行切换，并运行 status 巡检各宿主目录
python <butler_dir>/scripts/butler_cli.py --json organize --plan migration_plan.json --confirm
python <butler_dir>/scripts/butler_cli.py --json status
```

---

## 逆向转换：组织化形态随时转回扁平化形态

- **事务级字节原样回滚（`rollback`）**：将 `organize` 迁移前的所有历史平铺目录、整仓 `.git`、历史联接与跨端副本 100% 原位还原：
  ```bash
  python ~/.skill-butler/butler/scripts/butler_cli.py rollback --tx latest --dry-run
  python ~/.skill-butler/butler/scripts/butler_cli.py rollback --tx latest --confirm
  ```
- **通用扁平化导出（`flatten`）**：将全部（`all`）、某套件（`suite:<id>`）或某类目（`category:<prefix>`）技能（含新装或魔改项，自动在同级物化 `shared-references` 等共享目录）导出为独立物理文件夹，可选 `--unmount-butler` 彻底切回无管家原生扁平模式：
  ```bash
  python ~/.skill-butler/butler/scripts/butler_cli.py flatten --scope all --mode copy --unmount-butler --dry-run
  python ~/.skill-butler/butler/scripts/butler_cli.py flatten --scope all --mode copy --unmount-butler --confirm
  ```
