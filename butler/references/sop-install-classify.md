# 发现、安装归类与套件主变体纳管标准作业程序

## 适用场景与核心原则

当用户希望寻找外部新 Skill、安装指定仓库/本地目录中的 Skill、将成套多技能仓库纳入管理，或提炼对话创建自研新 Skill 时执行本规程（下文中 `<butler_dir>` 指当前所读 `SKILL.md` 所在的物理目录）。

- **绝对禁止平铺直装**：任何外部拉取工具或自研产出物**严禁**直接写入 `~/.agents/skills/`、`~/.claude/skills/` 或 `~/.codex/skills/` 等宿主扫描目录，必须先落入暂存检疫沙箱或外部临时目录，经归类确认后由确定性脚本入库。
- **宿主内置技能只读保护**：各宿主内置目录（如 `.system/`、`builtin/`）中的原生技能经过宿主专门适配调优，必须**永久只读保留**，严禁修改、迁移或以同名软链遮蔽。

## 生态能力编排复用

- **外部技能发现与准入核验**：若库内已纳管 `find-skills`（位于 `meta/discovery`），先按需读取其规范检索候选仓库并核验官方源、星标与质量；拉取时强制指定输出目录为临时路径或 `staging/`。
- **自研技能编写与触发评测**：若用户要求从当前工作流沉淀新 Skill，优先编排调用自研编写元技能或宿主只读内置的 `skill-creator` 完成结构化撰写与触发词校验，产出目录交由下列流程统一归类入库。

## 源形态探测与套件主变体筛选

在入库前先执行只读探测：

```bash
python "<butler_dir>/scripts/butler_cli.py" --json inspect "<候选源路径>"
```

### 成套技能集默认自成一类（单一分类轴）

当 `detected_kind` 为 `skill_suite`（仓库自带多技能与目录体系）时，优先建议用户采用**成套技能集（`suites/<suite-id>`）**整体纳管，保留其内聚工作流与共享引用目录（如 `shared-references/`）：

- **单一分类轴与默认归口**：系统仅以 `skills[].category`（取值来自 `ledger/taxonomy.yaml`）作为唯一分类字段；上游仓库原生目录仅用于溯源与物理结构留存，不映射为嵌套分类。成套技能集默认整包归入 `--default-category` 指定的**一个**规范多级分类（一个套件一类），套件元数据记录 `default_category`，成员在 `vault/` 内扁平存放、共享目录仍按其内聚结构保留。
- **尊重用户显式二次归类**：若用户**明确**要求对已有成套仓库做二次归类（无论在原套装基础上细分，还是打散映射到自定义类别、不用仓库原生组织形式），必须尊重并执行该选择，仅默认不推荐：导入时可用 `--category-map <JSON>` 按技能名指定映射，纳管后可用 `reclassify` 单技能调整，或用 `reclassify-suite` 将整套统一迁至另一类目（同时更新套件 `default_category` 与全部成员 `category`，物理目录保持内聚不变）。若用户未明确要求二次归类，不得自动按成员内容拆分套件类目。
- **套件主变体筛选（Suite Variant Filter）**：若探测报告显示 `has_parallel_variants: true`（例如仓库同时包含同级或嵌套的 `skills/`、`skills-codex/` 等多套面向不同宿主的平行同名目录），**严禁全量盲目导入**！必须提示用户指定**唯一激活入检索索引的主变体**（通常推荐 `skills`），其余平行变体由脚本自动留存至 `sources/<suite-id>/` 备查（亦可按需通过 `--agent-variant` 绑定给特定宿主）；若仓库顶层附带 `tools/`、`mcp-servers/` 等伴生运行时脚本，脚本会自动留存 `sources/<suite-id>/repo` 完整运行时树并推断核心流水线 `entrypoints`：

```bash
# 先用 --dry-run 预览激活变体与留存备查变体
python "<butler_dir>/scripts/butler_cli.py" --json import-suite "<仓库路径>" \
  --suite "<suite-id>" --title "<名称>" --description "<定位>" \
  --variant "skills" --default-category "<L1/L2[/L3]>" --dry-run
```

- **裂变告警与归口审计**：套件成员默认不参与 30+ 分类裂变告警（避免被拆散后误触发裂变建议）；`audit` 会对偏离套件 `default_category` 的成员输出 `suite_category_deviations` 提示（不阻断）。若属用户显式二次归类可忽略；如需恢复统一归口，执行 `reclassify-suite <suite-id> --category "<L1/L2[/L3]>" --dry-run` 预览后再正式执行。

若该套件在宿主外部伴生目录（如 `~/.<tool>/repo`）依赖全局路径指针定位伴生脚本，导入后可执行 `python "<butler_dir>/scripts/butler_cli.py" reconcile-pointers --dry-run` 巡检并一键对齐外部指针。

### 单技能暂存与四重冲突预检

当 `detected_kind` 为 `single_skill` 时，执行暂存检疫：

```bash
python "<butler_dir>/scripts/butler_cli.py" --json stage "<技能目录>" --source-ref "<来源标识>"
```

根据 `precheck` 输出分流处理：
- `host_builtin_collisions` 非空：提醒用户宿主已内置同名原生技能（只读保留），若后续需常驻挂载必须使用命名空间前缀 ID 或在对应宿主 DIY 中排除。
- `exact_duplicates` 非空：内容哈希完全一致，属于跨目录冗余拷贝，直接执行 `abort` 并复用既有资产。
- `homonyms` 非空：同源异构则转入 `sop-update-conflict.md` 更新流；异源同名则强制在 `commit` 时赋予 `<namespace>--<name>` 唯一 ID 并必填 `--routing-hint`。
- `similar_skills` 非空：提醒存在功能相近的存量技能，协商设定 `--conflict-group`、`--role`（`primary` / `specialized`）及清晰的一句话 `--routing-hint`（供后续路由时一句话对比推荐）。

## 多级规范归类、动态扩展与常驻确认

- **多级分类选择与 30+ 裂变治理**：
  - 对照 `ledger/taxonomy.yaml` 选择规范的 `<L1>/<L2>` 或预设三级 `<L1>/<L2>/<L3>` 路径，严禁针对个别技能随意杜撰顶层分类。
  - 若现有子类确实缺失通用领域，或某分类节点直属独立技能达到 `30+` 触发 `fission_alerts` 裂变建议，可通过命令行动态注册第三级（或更深裂变级）子类并通过 `reclassify` 细化迁移；亦可按用户偏好结合结构化 `--tags` 与 `--conflict-group` 做进阶细分（套件成员默认不参与该裂变告警）：
  ```bash
  python "<butler_dir>/scripts/butler_cli.py" add-category "<L1/L2/L3>" --title "<标题>" --summary "<边界说明>"
  ```
- **双轨常驻与跨 Agent DIY 确认**：
  - 默认设为 `on_demand`（仅存 `vault/` 按需披露）；
  - 仅贯穿 Agent 各阶段的横切守卫技能可设 `always_on`（必填 `--residency-reason`），阶段高频工具可设 `pinned`；
  - 默认所有受管 Agent 共享同一套全局常驻配置；若用户需为特定 Agent 增减专属挂载，使用 `butler_cli.py diy <agent> --add/--exclude <id>`。
- **用户确认后原子入库**：向用户展示“拟定 ID、多级分类（或所属套件）、标签、消歧提示、驻留模式”极简确认卡，获准后调用 `butler_cli.py commit`（及必要时的 `butler_cli.py pin`）。

## 防越界借口封堵清单

| 常见错误念头 | 强制纠正铁律 |
| :--- | :--- |
| “为了省事直接把 Skill 拷进 `~/.agents/skills/` 吧” | 绝对禁止！违反物理隔离不变量，必须走 `stage` + `commit` 入 `vault/`。 |
| “这个仓库里有 4 套宿主目录，干脆全导进去免得漏” | 绝对禁止！会导致检索索引瞬间涌入数倍同名冲突，必须用 `--variant` 只激活一套主变体。 |
| “分类树里没看到现成词，我直接手改 `registry.json` 写个新类名” | 绝对禁止手工拼接 JSON/YAML！扩展子类必须用 `add-category` 写入规范树。 |
