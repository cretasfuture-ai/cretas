-- Test fixture for the rejected catalog pair. Never run as a deployment rollback.
-- In this session set option_desc_fin.updated_rows to the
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
        ('INCOME_STATEMENT_QUERY', '利润表', '生成 factory 期间内利润表 (4 层: 收入 → 成本 → 毛利 → 净利润). read-only.（餐饮租户的菜品毛利、门店毛利分析有专用餐饮意图，不属于本意图）', '利润表（期间凭证）', '按已过账会计凭证生成指定期间的正式利润表，列会计收入、成本、毛利及净利润。不查业务单据口径的经营测算、菜品或门店毛利、仪表盘。'),
        ('INCOME_STATEMENT_QUERY', '利润表', '生成 factory 期间内利润表 (4 层: 收入 → 成本 → 毛利 → 净利润). read-only.', '利润表（期间凭证）', '按已过账会计凭证生成指定期间的正式利润表，列会计收入、成本、毛利及净利润。不查业务单据口径的经营测算、菜品或门店毛利、仪表盘。'),
        ('REPORT_DASHBOARD_OVERVIEW', '仪表盘总览', '获取工厂仪表盘总览数据', '工厂综合指标仪表盘', '查询工厂多个业务维度的总体指标和概况。不生成凭证三表或经营收入成本报表，不查单据关联或仓库批次明细。')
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
