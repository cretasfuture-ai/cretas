# OPTION-DESC-FIN 能力目录首选评测

基线 `40b05f137c3cadc5cda697edf8a6a0ca195d3446`。目录的两个资源副本同步更新，共 10 个意图。已入库以原料批次台账为准，待收以采购单缺口为准，待质检以到货后的检验队列为准。两个待收意图共用同一个工具。凭证三表、经营收入成本、工厂仪表盘和指定单据的关联分别描述。

## 三语盲测

独立会话最初提交中、英、西语各 20 题，题目和答案分开锁定。两版运行和一次针对缺读数的补测结束后才读取答案。任务卡随后追加中文优先，并点名英语和意大利语。原 60 题保留，另由独立会话冻结 20 道意大利语题。规范化指纹与已有开发集和封存集指纹均无交集。题目、答案和逐题 trace 留在本地 `agent-queue/outbox/OPTION-DESC-FIN`。

### 中文验收

| 类别 | Luna Choice 首选 | 阿里云 Choice 首选 | 阿里云 + Qwen 退路意图 |
| --- | ---: | ---: | ---: |
| 凭证三表 | 9 → 10 / 10 | 7 → 10 / 10 | 8 → 10 / 10 |
| 经营收入成本 | 1 → 2 / 2 | 1 → 1 / 2 | 2 → 1 / 2 |
| 工厂仪表盘 | 1 → 2 / 2 | 2 → 2 / 2 | 2 → 2 / 2 |
| 指定单据关联 | 1 → 1 / 1 | 0 → 1 / 1 | 1 → 1 / 1 |
| 已入库原料批次 | 2 → 2 / 2 | 1 → 2 / 2 | 2 → 2 / 2 |
| 采购待收 | 2 → 2 / 2 | 2 → 2 / 2 | 2 → 2 / 2 |
| 到货待质检 | 1 → 1 / 1 | 1 → 1 / 1 | 1 → 1 / 1 |

候选版中文三表均为 10/10，Luna 有一题基线未返回分布。中文经营收入成本在组合退路从 2/2 降至 1/2，失配见下表。中文验收未全过线，计分后未再调文案。

### 首轮 60 题原始合计

| 类别 | Luna Choice 首选 | 阿里云 Choice 首选 | 阿里云 + Qwen 退路意图 |
| --- | ---: | ---: | ---: |
| 资产负债表 | 10 → 10 / 10 | 8 → 9 / 10 | 9 → 9 / 10 |
| 利润表 | 7 → 9 / 10 | 0 → 10 / 10 | 4 → 10 / 10 |
| 现金流量表 | 7 → 7 / 10 | 7 → 6 / 10 | 8 → 7 / 10 |
| **三表合计** | **24 → 26 / 30** | **15 → 25 / 30** | **21 → 26 / 30** |
| 经营收入成本 | 2 → 3 / 5 | 1 → 1 / 5 | 3 → 3 / 5 |
| 工厂仪表盘 | 3 → 4 / 5 | 4 → 4 / 5 | 4 → 4 / 5 |
| 指定单据关联 | 4 → 5 / 5 | 1 → 4 / 5 | 4 → 5 / 5 |
| 已入库原料批次 | 5 → 4 / 5 | 3 → 4 / 5 | 5 → 4 / 5 |
| 采购待收 | 3 → 4 / 5 | 3 → 3 / 5 | 3 → 4 / 5 |
| 到货待质检 | 4 → 4 / 5 | 4 → 4 / 5 | 4 → 4 / 5 |

60 题全部有 trace，Luna 仍有 5 对前后读数因超时或熔断不全，全题分母包含这些缺测。阿里云和组合退路的 60 对均完整，逐码复核了 120 组阿里云输入与候选来源。

| 题号 | 从命中到失配 |
| --- | --- |
| `Q-EDFEF530DA` | 经营收入成本，阿里云 Choice 和组合退路均改选 `UNSUPPORTED_CAPABILITY` |
| `Q-AA34EAC530` | 现金流量表，Luna 改选 `__NONE__`，阿里云 Choice 改选 `__CLARIFY__`，组合退路改选 `FINANCE_PPT_EXPORT` |
| `Q-BCEA8D7847` | 已入库，Luna 改选 `__NONE__`，组合退路改选 `SUPPLIER_DELIVERY_ETA` |

### 英语与意大利语观察

| 子集 | Luna Choice 首选 | 阿里云 Choice 首选 | 阿里云 + Qwen 退路意图 |
| --- | ---: | ---: | ---: |
| 英语三表 | 7 → 9 / 10 | 5 → 9 / 10 | 7 → 10 / 10 |
| 英语其余 | 9 → 9 / 10 | 6 → 7 / 10 | 9 → 10 / 10 |
| 意大利语三表 | 10 → 10 / 10 | 2 → 7 / 10 | 8 → 9 / 10 |
| 意大利语其余 | 9 → 8 / 10 | 6 → 4 / 10 | 8 → 6 / 10 |

意大利语 20 题均有完整读数，核对了 40 组阿里云输入与来源。`Q-36DBC93A95` 已入库在阿里云 Choice 改为澄清，`Q-7EC2179BEC` 待收在 Luna、阿里云 Choice 和组合退路分别改选临期提醒、澄清、到货 ETA，`Q-6B06D78159` 现金流量表在组合退路改选资产负债表，`Q-3114CE841F` 经营收支在组合退路改选销售额与毛利，`Q-26A974B1A2` 仪表盘在 Luna、阿里云 Choice 和组合退路分别改为无匹配、澄清、利润表。

模型评测只到决策阶段。源码核对发现 `ToolRbacGuard.standardDenyMessage` 的权限拒绝模板和目录功能名使用中文，英意界面和固定提示的实际渲染及 AI 正文未验。任务卡的提交范围限目录、测试和读数。

## 可复核的测量范围

- 单轮使用 F006 可见的 275 项快照。两个版本共享同一次只读向量召回，各自使用目录文本重排并选择。重排不可用时记录 LLM 粗选及向量补足的来源。两版细选提示词完全相同时共享该次模型读数。
- `blind-trace.jsonl` 及 `blind-retry.jsonl` 保存实际传给阿里云的 `aliyun_order`，`candidate_sources` 按码记录来源，概率在 `aliyun.probabilities`。传输顺序以 `aliyun_order` 为准，粗选来源表也保留被模型输入上限截掉的条目。Qwen 动作与既有 `decide_v3` 同时记录，评测退路的阿里云超时预算为 5 秒。
- `run_option_desc_fin_eval.py` 的 `run` 子命令只接收题面或回归输入。`score` 子命令在模型调用完毕后离线接收金标。`freeze-regression` 从存在的案例选取每个目录意图一例，缺口用已存在的仓内例句或旧评测读数补齐。评测只做决策和只读召回，无业务工具调用。
- 线上匹配器的选项名和说明来自 `ai_intent_configs` 快照。本卡限定目录、测试和读数，因此评测进程注入目录文案做反事实对照。部署目录资源本身不会替换匹配器的 DB 文案。`#2166` 在盲测时仍开放，`orchestrator.py` 及生产飞轮 trace 未改，逐候选来源记录在评测 trace。已应用的 V51 迁移字节保持原样。
- V51 合约测试固定旧迁移哈希，按封存措辞复算，并继续逐字比较生成结果。直接运行 `generate_factory_intent_migration.py --check` 读取的是现行目录，因这 10 项措辞与历史 V51 不同而退出 1。

盲题 SHA-256 `d7d85a7de042d55934f6af85dac6a756858b44bc591ffd6dc49615d88e848a7c`，答案 SHA-256 `901da21ebd583532745512606b99efe5f587b6297f399116b84e23a033966b17`。意大利语题面 SHA-256 `06158856b41271231324ad10a444a75c79d10a0c340b2bad1b5c7eec454737cf`，答案 SHA-256 `17a7fb9ae68240061e851c98c65d75b96919e0fd1c58bfc5697455c251b7fd3e`。候选目录 SHA-256 `b188a349e634665126f5dbe4dcdaa9c26a95ea4f383a396d11324e68adbcaf19`。

## 全目录回归

覆盖全部 275 个规范意图，每项一例。其中 260 例来自既有工厂准确率测试，其余 15 例来自既有迁移示例、测试或历史评测记录。早期试跑输入混入旧验收题，已中止，读数未用于正式回归。正式输入 SHA-256 `a66d245630cb93f04f2ce4669efb399cec7238c33c71f93c290cea1063581d7c`。

Luna 首选 233 → 233/275，阿里云 Choice 209 → 214/275。逐题仍有 22 个已命中首选改为失配。`REPORT_DASHBOARD_OVERVIEW` 一例 Luna 基线在补测后仍缺读数，候选命中。另核对了 550 组阿里云候选输入与来源。此回归只评首选，不执行动作。

| 原命中意图（每项一例） | Luna 改选 | 阿里云 Choice 改选 |
| --- | --- | --- |
| `ADDITIVE_CHECK` | `ADDITIVE_COMPLIANCE` | — |
| `ADDITIVE_COMPLIANCE_QUALITY` | `ADDITIVE_COMPLIANCE` | — |
| `ALERT_TRIAGE` | — | `__CLARIFY__` |
| `BATCH_TRACE_BY_CUSTOMER` | — | `SHIPMENT_QUERY` |
| `FACTORY_MR_GENERATE` | `__NONE__` | — |
| `FACTORY_MR_QUERY_PENDING` | `__NONE__` | — |
| `FOOD_SAMPLE_CREATE` | — | `__CLARIFY__` |
| `INVENTORY_GAIN_INBOUND` | `PERIOD_STATUS_QUERY` | — |
| `MATERIAL_BATCH_QUERY` | `__NONE__` | — |
| `MATERIAL_LOW_STOCK_ALERT` | `__NONE__` | — |
| `MONTHLY_FINANCIAL_CLOSE` | — | `__CLARIFY__` |
| `PERIOD_CONFIRM_CLOSE` | `PERIOD_REQUEST_CLOSE` | — |
| `QUALITY_CHIEF_WORKDESK` | `QUALITY_CRITICAL_ITEMS` | — |
| `REPORT_INVENTORY` | `REPORT_DASHBOARD_OVERVIEW` | — |
| `REPORT_SALES_MARGIN_SUMMARY` | `INCOME_STATEMENT_QUERY` | `UNSUPPORTED_CAPABILITY` |
| `SSOP_SCHEDULE_PLAN_CREATE` | `SSOP_DAILY_SANITATION` | `__CLARIFY__` |
| `SUPPLIER_BY_CATEGORY` | `SUPPLIER_SEARCH` | — |
| `SUPPLIER_DELIVERY_ETA` | `MATERIAL_TODAY_RECEIVING_QUERY` | — |
| `TRACE_CODE_FORMAT` | `__NONE__` | `__CLARIFY__` |

`regression-final-score.json` 保存这些失配对应的原用例 ID。候选 Python 目录、决策层、退路及 trace 合约测试 105/105，通过语义评测工具测试 42/42。直接的 V51 检查差异和模型验收未通过项分别保留在本地回执。
