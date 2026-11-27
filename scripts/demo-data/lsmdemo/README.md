# LSMDEMO 数据重整第一阶段

本目录用于 LSMDEMO-DATA-1127。业务日期窗口为 2026-06-01 至 2026-11-27。第二阶段的审批、期间、端到端写入和业务表回滚验证由后续任务管理。

## 捕获和归档

先用生产统一登录以及 `/auth/me` 核对 `lsmdemo_admin` 和 `LSMDEMO`。使用服务器现有 PostgreSQL 本机连接。预检在两库运行 `capture.sql`，缺省及 `-v commit_snapshot=0` 都会回滚。脚本检查实际连接、角色、DDL 触发器、默认 ACL 和跨厂关联。出现跨租户异常时保留日志并停止。

```bash
# 47 主机，根用户。脚本从本任务专用目录运行。
bash backup.sh --tenant-proof-LSMDEMO
bash restore-drill.sh --rollback
```

备份目录为 `/www/wwwroot/cretas/backups/lsmdemo_rebuild_20261127`。每库分别在一致性事务里捕获到同名 schema。源为应用使用的 `public` 表，包含零行表。一般表使用 `factory_id = 'LSMDEMO'`。工厂根、明确的 `tenant_id` 表、双端均为本厂的调拨和子表使用脚本中的明确归属条件。归档通过 `pg_dump -Fc` 读取这一快照 schema。保留物理行、软删和零行表，清单逐表列所有权和行数。在目录内运行 `sha256sum -c SHA256SUMS` 校验归档和清单。

两个数据库各自提交。如果发生中断，保留已经生成的目录、schema 和日志。逐库确认以下状态后继续对应步骤。

1. schema 不存在且未完成该库捕获时，先重跑该库回滚预检。再次捕获时只使用该库的明确连接和 `-v commit_snapshot=1`，输出暂存 CSV，提交成功后移到正式清单。
2. schema 已存在时，通过其 `_snapshot_manifest` 回读逐表清单，核对现有 CSV。缺归档或截断的归档应从这一 schema 用同样的 `pg_dump` 命令生成新暂存文件，验证后发布。保留旧文件作为诊断记录。
3. 两库都齐全后，计算四个文件的 SHA-256、核对 archive TOC 中的唯一 schema 及表数量，然后从文件做回滚演练。目录和归档仅供 root 读取。

归档恢复演练在每个数据库事务内临时改名原快照 schema，重放文件并逐表比较记录及重复次数，随后固定执行 `ROLLBACK`。检查日志中的 `RESTORE_VERIFIED` 和 `ROLLBACK_VERIFIED`。实际业务表的原位恢复需另在隔离库完成外键、逻辑关联、账务、库存和副作用验证。

`inventory.sql`、`anomalies.sql` 读快照并输出聚合。主库才执行 `anomalies.sql`。`references.sql` 以租户快照中的关联键反查当前应用父表，只输出未匹配的约束名和数量。名称命中是候选筛选，清理仍需使用依赖闭包和明确 ID。

## 请求预览

```bash
python3 preview.py --dry-run --day 2026-10-21 --master /private/verified-master.json
```

输入包含实时核对过的 `factoryId`、`supplierId`、`customerId`、`rawWarehouseId`、`productId`、`materialId`、`packagingId`、`workflowRevisionId`。预览 SKU 对应 250 g／盒的已发布六步工艺。销售及采购价格是计划假设。请求和日期 SQL 都输出成 JSON Lines，带状态前提以及由真实 API 响应填充的占位符。程序没有 HTTP 或 SQL 传输。生产业务写入由获批后的执行器实现并经隔离链路验证。
