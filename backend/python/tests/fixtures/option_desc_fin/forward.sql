-- Test fixture for the rejected catalog pair. Never run as a deployment migration.
-- Accept only the complete known old batch or the complete already-applied batch.
-- Capture OPTION_DESC_FIN_UPDATED from the Flyway WARN log for manual rollback.
DO $option_desc_fin$
DECLARE
    expected integer;
    found_count integer;
    old_count integer;
    new_count integer;
    affected integer;
    updated_ids jsonb;
BEGIN
    WITH wording(code, old_name, old_description, new_name, new_description) AS (VALUES
        ('INCOME_STATEMENT_QUERY', '利润表', '生成 factory 期间内利润表 (4 层: 收入 → 成本 → 毛利 → 净利润). read-only.（餐饮租户的菜品毛利、门店毛利分析有专用餐饮意图，不属于本意图）', '利润表（期间凭证）', '按已过账会计凭证生成指定期间的正式利润表，列会计收入、成本、毛利及净利润。不查业务单据口径的经营测算、菜品或门店毛利、仪表盘。'),
        ('INCOME_STATEMENT_QUERY', '利润表', '生成 factory 期间内利润表 (4 层: 收入 → 成本 → 毛利 → 净利润). read-only.', '利润表（期间凭证）', '按已过账会计凭证生成指定期间的正式利润表，列会计收入、成本、毛利及净利润。不查业务单据口径的经营测算、菜品或门店毛利、仪表盘。'),
        ('REPORT_DASHBOARD_OVERVIEW', '仪表盘总览', '获取工厂仪表盘总览数据', '工厂综合指标仪表盘', '查询工厂多个业务维度的总体指标和概况。不生成凭证三表或经营收入成本报表，不查单据关联或仓库批次明细。')
    ), wanted AS MATERIALIZED (SELECT DISTINCT code FROM wording),
    locked AS MATERIALIZED (
        SELECT i.id, i.intent_code, i.intent_name, i.description,
               i.factory_id IS NULL AND i.is_active IS TRUE AND i.deleted_at IS NULL AS in_scope
        FROM ai_intent_configs i JOIN wanted w ON i.intent_code = w.code
        ORDER BY i.intent_code, i.id
        FOR UPDATE OF i
    ), classified AS MATERIALIZED (
        SELECT l.*, CASE WHEN NOT in_scope THEN 'drift'
            WHEN EXISTS (SELECT 1 FROM wording w WHERE w.code = l.intent_code
                AND (l.intent_name, l.description) IS NOT DISTINCT FROM (w.new_name, w.new_description)) THEN 'new'
            WHEN EXISTS (SELECT 1 FROM wording w WHERE w.code = l.intent_code
                AND (l.intent_name, l.description) IS NOT DISTINCT FROM (w.old_name, w.old_description)) THEN 'old'
            ELSE 'drift' END AS row_state
        FROM locked l
    ), stats AS MATERIALIZED (
        SELECT (SELECT count(*) FROM wanted) AS expected, count(*) AS found_count,
               count(*) FILTER (WHERE row_state = 'old') AS old_count,
               count(*) FILTER (WHERE row_state = 'new') AS new_count
        FROM classified
    ), changed AS (
        UPDATE ai_intent_configs i SET intent_name = w.new_name, description = w.new_description
        FROM classified c JOIN wording w ON w.code = c.intent_code
          AND (c.intent_name, c.description) IS NOT DISTINCT FROM (w.old_name, w.old_description), stats s
        WHERE i.id = c.id AND c.row_state = 'old'
          AND s.found_count = s.expected AND s.old_count = s.expected
        RETURNING i.intent_code, i.id, md5(jsonb_build_array(w.old_name, w.old_description)::text) AS old_hash
    )
    SELECT s.expected, s.found_count, s.old_count, s.new_count,
           (SELECT count(*) FROM changed),
           (SELECT COALESCE(jsonb_object_agg(intent_code, jsonb_build_object('id', id, 'old_hash', old_hash)), '{}'::jsonb)
            FROM changed)
    INTO expected, found_count, old_count, new_count, affected, updated_ids FROM stats s;

    IF found_count <> expected OR (old_count <> expected AND new_count <> expected) THEN
        RAISE EXCEPTION 'OPTION_DESC_FIN invalid batch: expected %, found %, old %, new %',
            expected, found_count, old_count, new_count;
    END IF;
    IF affected <> old_count OR affected <> (SELECT count(*) FROM jsonb_object_keys(updated_ids)) THEN
        RAISE EXCEPTION 'OPTION_DESC_FIN row-count mismatch: expected %, updated %', old_count, affected;
    END IF;
    RAISE WARNING SQLSTATE '01000' USING MESSAGE = format('OPTION_DESC_FIN_UPDATED %s (rows %s)', updated_ids, affected);
END
$option_desc_fin$;
