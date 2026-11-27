# LSMDEMO 每日数据

Aurora 于上海时间 23:00 读取 LSMDEMO 在用主数据与前七天摘要。Ollama 允许使用本机 `qwen3.5:27b` 和 `qwen3:14b`，优先使用前者。模型返回的 JSON 经 Schema 和业务校验后才进入执行器。最多三次尝试，并记录每次推理与校验的耗时。模型输出只选择主数据和业务数量，API 路由、权限、审批、库存和会计规则由执行器固定。

V1 沿用 #2319 验收过的六工序、25 kg 投料、250 g/盒链。日计划的出成率是成品净重除以投料重。结算同时记录抽样不合格盒数和合格盒占比。终检只放行合格的成品批。采购覆盖单批需求的 105–120%，领料按当批采购收货批号逐笔核对。车间有旧包材时在首笔写入前退出 1。报工前再核对新批的顺位、待扣量和单位。设备告警 API 仅在 LSMDEMO 无启用推送的注册设备时使用，冷链读数和考勤例外使用固定范围的 LSMDEMO SQL。

每天持久化一份计划和单据检查点，业务键为 `LSM-YYYYMMDD-NN`。正常重跑沿用计划和已确认单据。订单提交响应中断时按同一业务键、操作人、日期、单头和明细精确回读。其他结果不明的步骤保留原检查点，按对应 API 和业务 ID 对账后处理。前一营业日存在业务检查点且缺少当日完成证据时，后续日跑退出 1。已有历史主线订单的日期退出 2。`--date` 用于显式指定验收日期，等该日期实际到来后再运行，以便 AR、凭证和 ETL 都使用服务器当天日期。当期须已开放，午夜前保留四分钟给已发出的请求完成。

## 运行时文件

任务目录为 `~/.local/share/cretas-lsmdemo-daily`，权限 `0700`。以下文件由运行账号持有且权限为 `0600`。

- `credentials.env` 包含 `LSMDEMO_PREFLIGHT_PASSWORD` 和 `LSMDEMO_QUALITY_PASSWORD`，每行 `NAME=value`。读取时保留等号后原值。
- `runtime.json` 包含 `db_host`，指向 Aurora 已授权的 47 SSH 地址或别名。DB 端复用 #2319 的 `sudo -u postgres psql` 入口。上线前从 Aurora 实测数据库预检。
- `master-sample.json` 使用 P2 回执目录内确认的 LSMDEMO 主数据模板。每次运行重新核对 SKU、工艺版本、仓库和物料，供应商从覆盖全部 BOM 的在用演示供应商中选择。

将此目录的代码、#2319 执行器以及 `scripts/ops/aurora_chart_gateway.py` 放在同一检出树。用运行账号的 Python 虚拟环境安装 `requirements.txt`。运行前检查 Aurora 的 F006 网关状态和本地 Ollama。推理期间检查 F006 套接字和内存压力，F006 开始工作时退出本次推理。

```bash
python scripts/demo-data/lsmdemo/daily/run.py preflight
python scripts/demo-data/lsmdemo/daily/run.py execute
python scripts/demo-data/lsmdemo/daily/run.py probe --probe-model-port 1
```

在 `America/Los_Angeles` 的 Aurora 上，用同一个 Python 虚拟环境运行 `schedule.py --output <plist-path>`。发布时用 `plutil -lint` 检查该文件，再加载为 `gui/$(id -u)` 下的 `com.cretas.lsmdemo-daily`。当地冬令时 07:00、夏令时 08:00 对应上海 23:00。plist 注册两个候选小时，进程按上海时间确认当天触发。`schedule.py` 可输出下一次 23:00 的两地时间。以 `launchctl list com.cretas.lsmdemo-daily` 读回加载状态。

## 验证结果与退出码

每次进入日跑或手工诊断，`ledger.jsonl` 追加一行。完整 `status-<run_id>.json` 记录模块前后行数、源批 ID、库存、AR/AP、SmartBI 作业受理编号和批次事实行读数。SmartBI 完成判据使用租户状态推进及本次批次 ID 的事实行。

Windows 通过现有的 `aurora-mini-pomelox` SSH 路径定时拉取。运行 `python alerts.py --output <本地状态文件绝对路径>`，校验最新状态与 ledger 的运行 ID、退出码和数据一致后更新本地文件。拉取返回最近真实日跑的业务退出码。上海日期跨日后缺少前一日的日跑记录时返回 2，SSH 读取失败返回 3 并保留上次快照。手工预检结果不会覆盖日跑退出码。将 Aurora 的 `probe` 指向未监听的本机端口，将返回 2，可在两端按同一运行 ID 核对告警。

- `0` 日跑完成并读回正数的当天精确批次事实，或已完成所请求的只读预检。
- `1` 数据校验、对账、隔离或链路异常。三家对照租户只要有计数变化便停止，即使变化来自另外一个运行任务。
- `2` 当次没有足够可信的样本。典型情况包括模型不可达、身份校验失败、日期还没到和历史主线已造数。

```bash
python -m unittest discover -s scripts/demo-data/lsmdemo/daily -p 'test*.py' -v
bash scripts/demo-data/lsmdemo/daily/test-events.sh
```
