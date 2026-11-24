-- Operator-run SQL. In this session set option_desc_fin.updated_rows to the
-- JSON object emitted by OPTION_DESC_FIN_UPDATED before invoking this file.
-- Only IDs proven updated by the forward migration, still at the new wording,
-- are eligible for rollback. Missing receipt fails closed.
DO $option_desc_fin$
DECLARE
    receipt jsonb := NULLIF(current_setting('option_desc_fin.updated_rows', true), '')::jsonb;
    affected integer;
BEGIN
    IF receipt IS NULL OR jsonb_typeof(receipt) <> 'object' THEN
        RAISE EXCEPTION 'OPTION_DESC_FIN rollback requires the migration JSON receipt';
    END IF;
    WITH wording(code, old_name, old_description, new_name, new_description) AS (VALUES
        ('BALANCE_SHEET_QUERY', '资产负债表', '生成 factory 指定 (year, month) 期末资产负债表 (中国 GAAP). read-only.', '资产负债表（期末凭证）', '按已过账会计凭证生成指定月末的资产、负债和所有者权益余额表（中国会计准则）。不查期间利润、现金流量、经营收入成本或仪表盘。'),
        ('BUSINESS_LINK_QUERY', '业务链路查询', '查询业务单跨域关联 (sales/purchase/production/return/sample 等)，返回 outbound (我关联了谁) + inbound (谁关联了我). 输入 ownerType + ownerId.', '指定业务单据的关联查询', '以一张销售、采购、生产、退货或打样单据的类型和标识为锚点，列出关联它或被它关联的单据。不查会计报表、经营汇总或全仓收货。'),
        ('CASHFLOW_STATEMENT_QUERY', '现金流量表', '生成 factory 期间内现金流量表 (直接法, 三类活动). read-only.', '现金流量表（期间凭证）', '按已过账会计凭证生成指定期间的现金流量表，直接法列经营、投资、筹资现金收支。不查期末资产负债、期间利润或往来余额。'),
        ('INCOME_STATEMENT_QUERY', '利润表', '生成 factory 期间内利润表 (4 层: 收入 → 成本 → 毛利 → 净利润). read-only.（餐饮租户的菜品毛利、门店毛利分析有专用餐饮意图，不属于本意图）', '利润表（期间凭证）', '按已过账会计凭证生成指定期间的正式利润表，列会计收入、成本、毛利及净利润。不查业务单据口径的经营测算、菜品或门店毛利、仪表盘。'),
        ('INCOME_STATEMENT_QUERY', '利润表', '生成 factory 期间内利润表 (4 层: 收入 → 成本 → 毛利 → 净利润). read-only.', '利润表（期间凭证）', '按已过账会计凭证生成指定期间的正式利润表，列会计收入、成本、毛利及净利润。不查业务单据口径的经营测算、菜品或门店毛利、仪表盘。'),
        ('MATERIAL_BATCH_QUERY', '原料批次查询', '查询原材料批次信息和库存', '已入库原料批次与库存查询', '查询已有入库记录的原料批次、入库日期及库存明细。不列采购单尚未收货的缺口，也不列已到货等待检验的工作队列。'),
        ('MATERIAL_TODAY_RECEIVING_QUERY', '今日待收货清单', '仓管查今天、明天要到哪些采购货（采购单待收清单）、某原料到货了没有；只管到货待收，不回答库存够不够、哪些原料快不够用、哪些快过期（那些用低库存预警和即将过期预警）。', '今日待收货清单', '按采购单查预期到货、尚未收齐的原料和剩余应收数量。不列已完成入库的原料批次，也不列货已到、正在等质检的批次。'),
        ('RECEIVE_QUALITY_CHECK_TODAY', '今日待质检批次', '查 INSPECTING 状态批次 + 今日新入库批次清单, 提醒仓管员通知质量主管. read-only.', '今日待质检批次', '查询收货后等质检的批次及质检提醒，含检验中状态，今日新入库批次仅供质检参考。不查常规已入库批次台账或采购待收货。'),
        ('REPORT_DASHBOARD_OVERVIEW', '仪表盘总览', '获取工厂仪表盘总览数据', '工厂综合指标仪表盘', '查询工厂多个业务维度的总体指标和概况。不生成凭证三表或经营收入成本报表，不查单据关联或仓库批次明细。'),
        ('REPORT_FINANCE', '财务报表', '生成财务成本分析报表', '经营收入成本报表', '按销售及生产业务数据汇总经营收入、分项成本、经营利润及往来余额。不生成已过账凭证口径的资产负债表、利润表或现金流量表。'),
        ('WAREHOUSE_TODAY_RECEIVING_PENDING', '今日 PO 待收清单', '仓管查今天、明天要到哪些采购货（采购单待收清单）、某原料到货了没有；只管到货待收，不回答库存够不够、哪些原料快不够用、哪些快过期（那些用低库存预警和即将过期预警）。', '仓库工作台今日采购待收清单', '仓库工作台查已确认、预计今天或更早到货且还未收齐的采购单。不列已入库的库存批次或收货后等待质检的批次。')
    )
    UPDATE ai_intent_configs i SET intent_name = w.old_name, description = w.old_description
    FROM wording w
    WHERE i.intent_code = w.code AND i.id = receipt -> w.code ->> 'id'
      AND md5(jsonb_build_array(w.old_name, w.old_description)::text) = receipt -> w.code ->> 'old_hash'
      AND i.factory_id IS NULL AND i.is_active IS TRUE AND i.deleted_at IS NULL
      AND (i.intent_name, i.description) IS NOT DISTINCT FROM (w.new_name, w.new_description);
    GET DIAGNOSTICS affected = ROW_COUNT;
    RAISE NOTICE 'OPTION_DESC_FIN_ROLLBACK rows %', affected;
END
$option_desc_fin$;
