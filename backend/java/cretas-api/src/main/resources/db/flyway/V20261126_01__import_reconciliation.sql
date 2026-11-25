-- B468 S1「文件导入后自动对账报警」: 运行记录 / 差异 / 来源映射 + 「发现的问题」处置来源 IMPORT_RECON_DIFF。
--   设计: agent-queue/outbox/SOURCE-DIFF-DESIGN-1125.md §4 / §7 S1。
--   上传在 smartbi 库, 差异在本库 (cretas): 上传提交后只插一条 PENDING 运行 (REQUIRES_NEW, 失败不影响上传),
--   由 Worker 执行。对账失败必落 FAILED 行 ("没核成", 不是"没有问题")。
--   ⛔ 一期只存数量 / 日期 / 编码 / 批号, 不读不存金额列; 默认只提示, 不拦、不改任何数。
-- 新表, 不回填。IF NOT EXISTS: 可重复执行。

-- 运行记录。status 比设计多一个 RUNNING (Worker 认领后; 部分唯一索引只限 PENDING, 所以认领后新上传可再开一条 PENDING)。
CREATE TABLE IF NOT EXISTS import_recon_runs (
    id                VARCHAR(36)  PRIMARY KEY,
    factory_id        VARCHAR(50)  NOT NULL,
    trigger_source    VARCHAR(32)  NOT NULL CHECK (trigger_source IN (
                          'UPLOAD', 'RETRY', 'CONFIRM', 'DELETE', 'MANUAL', 'DAILY_SWEEP')),
    upload_ids        JSONB        NOT NULL DEFAULT '[]'::jsonb,
    date_from         DATE,
    date_to           DATE,
    status            VARCHAR(16)  NOT NULL CHECK (status IN (
                          'PENDING', 'RUNNING', 'MEASURED', 'PARTIAL', 'NOT_MEASURED', 'FAILED')),
    not_measured      JSONB        NOT NULL DEFAULT '[]'::jsonb,
    compared_count    INTEGER      NOT NULL DEFAULT 0,
    found_count       INTEGER      NOT NULL DEFAULT 0,
    auto_closed_count INTEGER      NOT NULL DEFAULT 0,
    started_at        TIMESTAMP    NOT NULL DEFAULT NOW(),
    finished_at       TIMESTAMP,
    created_at        TIMESTAMP    NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMP    NOT NULL DEFAULT NOW(),
    version           BIGINT       NOT NULL DEFAULT 0
);

-- 每厂同时只有一条等待执行的运行: 多 sheet 上传 / 并发入队合并成一次跑
CREATE UNIQUE INDEX IF NOT EXISTS uk_import_recon_runs_one_pending
    ON import_recon_runs (factory_id) WHERE status = 'PENDING';
CREATE INDEX IF NOT EXISTS idx_import_recon_runs_factory_started
    ON import_recon_runs (factory_id, started_at DESC);

-- 差异。dedup_key = 规则 + 业务对象 + 日期 + 来源角色对; 活行唯一。
CREATE TABLE IF NOT EXISTS import_recon_diffs (
    id                VARCHAR(36)  PRIMARY KEY,
    factory_id        VARCHAR(50)  NOT NULL,
    dedup_key         VARCHAR(300) NOT NULL,
    rule              VARCHAR(32)  NOT NULL,
    biz_date          DATE,
    product_code      VARCHAR(64),
    product_type_id   VARCHAR(100),
    lot_no            TEXT,
    side_a            JSONB        NOT NULL,
    side_b            JSONB        NOT NULL,
    diff_value        NUMERIC(18,4),
    unit              VARCHAR(16),
    causes            JSONB        NOT NULL DEFAULT '[]'::jsonb,
    value_fingerprint VARCHAR(64)  NOT NULL,
    state             VARCHAR(16)  NOT NULL DEFAULT 'OPEN' CHECK (state IN ('OPEN', 'AUTO_CLOSED', 'SOURCE_REMOVED')),
    trusted_side      VARCHAR(8),
    first_run_id      VARCHAR(36)  NOT NULL,
    last_run_id       VARCHAR(36)  NOT NULL,
    created_at        TIMESTAMP    NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMP    NOT NULL DEFAULT NOW(),
    deleted_at        TIMESTAMP,
    version           BIGINT       NOT NULL DEFAULT 0
);

CREATE UNIQUE INDEX IF NOT EXISTS uk_import_recon_diffs_factory_dedup
    ON import_recon_diffs (factory_id, dedup_key) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_import_recon_diffs_factory_state_date
    ON import_recon_diffs (factory_id, state, biz_date);

-- 要核对的来源 (厂 + 表头签名 → 角色 + 哪一列是什么)。没有 enabled 的行 ⇒ 该厂不入队、不读任何数据 (默认全厂关)。
--   S1 只核 OUTPUT_BY_LOT / OUTPUT_BY_DAY; column_map 的写法见 ImportReconColumnMap。
CREATE TABLE IF NOT EXISTS import_recon_source_profiles (
    id                VARCHAR(36)  PRIMARY KEY,
    factory_id        VARCHAR(50)  NOT NULL,
    header_signature  VARCHAR(128) NOT NULL,
    role              VARCHAR(24)  NOT NULL CHECK (role IN ('OUTPUT_BY_LOT', 'OUTPUT_BY_DAY', 'STAGE_RECORD', 'PLAN')),
    column_map        JSONB        NOT NULL DEFAULT '{}'::jsonb,
    work_process_id   VARCHAR(100),
    independent       BOOLEAN      NOT NULL DEFAULT TRUE,
    enabled           BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at        TIMESTAMP    NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMP    NOT NULL DEFAULT NOW(),
    CONSTRAINT uk_import_recon_source_profiles UNIQUE (factory_id, header_signature)
);

-- 「发现的问题」处置来源加 IMPORT_RECON_DIFF (CHECK 在 V20261114_41 里是列内联约束, 自动命名)。
ALTER TABLE factory_issue_dispositions DROP CONSTRAINT IF EXISTS factory_issue_dispositions_source_type_check;
ALTER TABLE factory_issue_dispositions ADD CONSTRAINT factory_issue_dispositions_source_type_check
    CHECK (source_type IN ('SHORTAGE_CASE', 'DELIVERY_RISK', 'PROCESS_PARAM_DEVIATION',
                           'COST_DEVIATION', 'COLD_CHAIN_ALERT', 'DAILY_RECONCILE_RUN', 'IMPORT_RECON_DIFF'));

COMMENT ON TABLE import_recon_runs IS '文件导入后对账的运行记录; NOT_MEASURED / FAILED 必带原因, 不当「没有问题」。';
COMMENT ON TABLE import_recon_diffs IS '两份来源对不上的差异; 只记事实与两侧出处, 不改批次、不改文件。';
