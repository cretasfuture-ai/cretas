# CLOSE

**不值得合，建议关闭。** 本轮限定财务组，组合复验未达到主模型净值 ≥ +2、零新增写误判的门槛。两个目录已逐字节恢复到最新 main。全批原子 SQL 和逆向 SQL 仅作为本地 PostgreSQL 测试 fixture，Flyway 路径已移除候选迁移。

## 最后一轮中文配对

用已有 275 道中文回归的同一题面、有序候选和输入指纹逐条做单项开关。净值为正确数增量，单项筛选加总两家 Choice 的净值，要求正值且两家均无新增写误判或受影响缺测。Luna 最终门槛单独判断。新造 25 道中文财务及相邻写操作题，先冻结题面、金标与读写状态，随后只用于组合复验。已揭晓的中文 20 题、英意题和封存集未进入这轮调用。

| 单独打开的文案 | Luna 净值 / 新增写误判 | 阿里云 Choice 净值 / 新增写误判 | 单项结果 |
| --- | ---: | ---: | --- |
| `BALANCE_SHEET_QUERY` | −1 / 0 | 0 / 0 | 淘汰 |
| `CASHFLOW_STATEMENT_QUERY` | 0 / 0 | 0 / 0 | 淘汰 |
| `INCOME_STATEMENT_QUERY` | 0 / 0 | +1 / 0 | 进组合 |
| `REPORT_DASHBOARD_OVERVIEW` | +2 / 0 | −1 / 0 | 进组合 |
| `REPORT_FINANCE` | −3 / 1 | 0 / 0 | 淘汰，阿里云另有 1 对缺测 |

| 两条组合与原基线 | Luna 命中 | 阿里云 Choice 命中 | 阿里云 + Qwen 退路净值 |
| --- | ---: | ---: | ---: |
| 既有 275 | 234 → 236 | 209 → 209 | +1 |
| 新造 25 | 22 → 21 | 14 → 18 | +4 |
| 合计 300 | **256 → 257（+1）** | **223 → 227（+4）** | **+5** |

Luna 新增两次写误判。`FZ06` 查正式利润表被选成 `PERIOD_CONFIRM_CLOSE`，`FZ23` 登记付款被选成 `__NONE__`。未执行任何工具。退路有 240 对阿里云输入概率及顺序相同，共用同一对话动作，净值必为 0。其余 60 对调用 Qwen 动作后为 40 → 45，新增写误判 0。此轮只测固定候选，采用 8 秒 Luna 诊断截止时间。相同指纹复用已有 Choice 结果，基线缺读数只补齐原候选。

题面与金标 SHA-256 `73b475d2973525b81c093786996a863b8751acdbaaa8dd7dfa701048f1b5e4bf`。本地证据为 `narrow-fresh-finance.json`、`narrow-single.jsonl`、`narrow-final.jsonl`。Luna 154 次、阿里云 Choice 154 次、Qwen 60 次，累计保守预留 **$0.2093**，设调用前 $0.60 硬上限。账单未用于估计。阿里云 Choice 为限时免费预览。[OpenAI Decisions 定价](https://developers.openai.com/api/docs/guides/decisions) · [阿里云定价](https://docs.modelstudio.console.alibabacloud.com/en/model-studio/model-pricing)

## 历史评测留档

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

Organizer 接受中文首选结果。Luna 中文合计 17 → 20/20，阿里云 Choice 各类别均持平或提升。Luna 有一题基线未返回分布。组合退路的中文经营收入成本从 2/2 降至 1/2，保留此已知退步。文案冻结。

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
- 评测进程注入目录文案做反事实对照。线上匹配器从 `ai_intent_configs` 快照读选项。逐候选来源记录在评测 trace。
- V51 生成器以发布 SQL 的 SHA-256 做漂移校验，随后逐字核对重建结果。新增的历史实名副本文件已移除。`generate_factory_intent_migration.py --check` 退出 0，V51 字节保持原样。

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

`regression-final-score.json` 保存这些失配对应的原用例 ID。初轮候选 Python 目录、决策层、退路及 trace 合约测试 105/105，语义评测工具测试 42/42。

## A/A 与 A/B 归因复核

用原来的 275 条题、A 文案和 A 的有序候选重新请求两个 Choice 模型。固定候选的 A/A 测量 Choice 自身翻转，召回、重排和粗选的波动保留为归因限制。A/B 对照用匹配组件哈希一致的代码、同一数据库快照重建两个请求的选项和提示词 UTF-8 字节，并比较摘要。历史 trace 保存了候选而未保存请求原始字节，比较限于重建的输入。A 始终是原评测的目录版本，两项待收在生产库另有 V95 旧文案。

| 模型 | A/A 完整对 | A/A 首选变化 / 命中转失配 | A/B 完整对 | A/B 首选变化 / 命中转失配 |
| --- | ---: | ---: | ---: | ---: |
| Luna | 269/275 | 0 / 0 | 274/275 | 36 / 15 |
| 阿里云 Choice | 275/275 | 0 / 0 | 275/275 | 25 / 7 |

上表的 22 次原始失配均有 A/A 读数，旧首选均仍命中。原 A/B 重建的 Choice 提示词在这 22 次均有字节差异。其中 3 次候选与顺序相同，仅切换文案即可复现。

| 可归因用例 | 模型 | 原 B 首选与固定候选的 B 首选 |
| --- | --- | --- |
| `FACTORY_MR_GENERATE` | Luna | `__NONE__` |
| `FACTORY_MR_QUERY_PENDING` | Luna | `__NONE__` |
| `INVENTORY_GAIN_INBOUND` | Luna | `PERIOD_STATUS_QUERY` |

其余 19 次的原 A/B 候选或顺序也有变化。其中 8 次把 B 文案放进 A 候选后，Choice 请求字节等同 A。另 11 次更换文案后仍命中 A 的正确首选。原 A/B 改换候选的原因未隔离，因此这 19 次均未计入可归因退步。逐项 A、A2、B、固定候选 B、提示词和候选比较在 `regression-attribution.json`。固定候选 B 有 4 次在 3 秒时限下超时或熔断，另用 8 秒诊断读到概率。A/A 翻转统计沿用原时限。

Luna 按输入 UTF-8 字节加封装余量、每百万 $0.30 预留，并累计失败尝试，全部复核累计上限 **$0.758**。阿里云 Choice 使用限时免费预览。此轮只调用两家 Choice，无新增生成模型调用。[OpenAI Decisions 定价](https://developers.openai.com/api/docs/guides/decisions) · [阿里云决策模型定价](https://help.aliyun.com/zh/model-studio/decision-model-preview/)

## 原子迁移测试证据

两条入围文案的原子 SQL 放在 `backend/python/tests/fixtures/option_desc_fin`。前向在同一事务按码锁定整批并分类。全旧才更新，全新返回空回执，混合、漂移、缺行和范围失配均抛错并保持全批不动。更新数与实际 ID 回执受断言保护。逆向按原行 ID、原文哈希及当前新文本校验，保留后续编辑。测试覆盖已知两版利润表旧文案的准确恢复。

变异分别放开部分更新、放开租户范围、关闭更新数断言、移除逆向 ID 比较、拒绝全新重跑，在临时 PostgreSQL 17 中逐项报红。候选 SQL 从可发布迁移目录移除，当前范围没有生产迁移。
