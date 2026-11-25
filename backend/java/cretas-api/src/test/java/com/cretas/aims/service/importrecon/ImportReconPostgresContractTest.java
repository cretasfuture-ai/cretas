package com.cretas.aims.service.importrecon;

import com.cretas.aims.entity.importrecon.ImportReconDiff;
import com.cretas.aims.entity.importrecon.ImportReconRun;
import com.cretas.aims.entity.importrecon.ImportReconSourceProfile;
import com.cretas.aims.entity.smartbi.enums.UploadStatus;
import com.cretas.aims.entity.smartbi.postgres.SmartBiDynamicData;
import com.cretas.aims.entity.smartbi.postgres.SmartBiPgExcelUpload;
import com.cretas.aims.integration.DisposablePostgresTargetGuard;
import com.cretas.aims.repository.importrecon.ImportReconDiffRepository;
import com.cretas.aims.repository.importrecon.ImportReconRunRepository;
import com.cretas.aims.repository.importrecon.ImportReconSourceProfileRepository;
import com.cretas.aims.repository.smartbi.postgres.SmartBiDynamicDataRepository;
import com.cretas.aims.repository.smartbi.postgres.SmartBiPgExcelUploadRepository;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.autoconfigure.domain.EntityScan;
import org.springframework.boot.test.autoconfigure.jdbc.AutoConfigureTestDatabase;
import org.springframework.boot.test.autoconfigure.orm.jpa.DataJpaTest;
import org.springframework.context.annotation.Import;
import org.springframework.core.io.ClassPathResource;
import org.springframework.data.domain.PageRequest;
import org.springframework.data.jpa.repository.config.EnableJpaRepositories;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.init.ScriptUtils;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionTemplate;

import javax.sql.DataSource;
import java.sql.Connection;
import java.math.BigDecimal;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.stream.Collectors;
import java.util.stream.IntStream;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * 导入对账在真实 PostgreSQL 上 (B468 S1 验收 10): 部分唯一索引、并发入队只留 1 条 PENDING、新 Repository 查询在真实 JPA 上下文里能跑。
 * 需要 CRETAS_WORKFLOW_PG_URL + CRETAS_WORKFLOW_PG_VERIFY=true (一次性库, 由 DisposablePostgresTargetGuard 把关)。
 * H2 不支持部分索引; 而 ddl-auto=create 建的表没有列默认值和 CHECK, 迁移的 CREATE TABLE IF NOT EXISTS 会被跳过。
 * 所以先删掉 Hibernate 建的这三张表, 再原样执行真实迁移, 测的才是上线的那份 SQL (及实体与它的映射)。
 */
@EnabledIfEnvironmentVariable(named = "CRETAS_WORKFLOW_PG_URL", matches = ".+")
@DataJpaTest(showSql = false)
@AutoConfigureTestDatabase(replace = AutoConfigureTestDatabase.Replace.NONE)
@ActiveProfiles("test")
@EntityScan(basePackages = "com.cretas.aims.entity")
@EnableJpaRepositories(basePackages = {"com.cretas.aims.repository.importrecon",
        "com.cretas.aims.repository.smartbi.postgres"})
@Import({ImportReconRunStore.class, ImportReconEnqueuer.class})
@Transactional(propagation = Propagation.NOT_SUPPORTED)
class ImportReconPostgresContractTest {

    @DynamicPropertySource
    static void database(DynamicPropertyRegistry registry) {
        registry.add("spring.datasource.url", ImportReconPostgresContractTest::url);
        registry.add("spring.datasource.driver-class-name", () -> "org.postgresql.Driver");
        registry.add("spring.datasource.username", () -> System.getenv().getOrDefault("CRETAS_WORKFLOW_PG_USER", "cretas_ci"));
        registry.add("spring.datasource.password", () -> System.getenv().getOrDefault("CRETAS_WORKFLOW_PG_PASSWORD", ""));
        registry.add("spring.jpa.database-platform", () -> "org.hibernate.dialect.PostgreSQLDialect");
        registry.add("spring.jpa.properties.hibernate.dialect", () -> "org.hibernate.dialect.PostgreSQLDialect");
        registry.add("spring.jpa.hibernate.ddl-auto", () -> "create");
    }

    private static String url() {
        String url = System.getenv("CRETAS_WORKFLOW_PG_URL");
        if (url == null || url.isBlank() || !"true".equals(System.getenv("CRETAS_WORKFLOW_PG_VERIFY"))) {
            throw new IllegalStateException("CRETAS_WORKFLOW_PG_URL and CRETAS_WORKFLOW_PG_VERIFY=true must be set together");
        }
        String safe = DisposablePostgresTargetGuard.requireSafeUrl(url);
        return safe.contains("stringtype=") ? safe : safe + (safe.contains("?") ? "&" : "?") + "stringtype=unspecified";
    }

    @Autowired DataSource dataSource;
    @Autowired JdbcTemplate jdbc;
    @Autowired ImportReconEnqueuer enqueuer;
    @Autowired ImportReconRunRepository runs;
    @Autowired ImportReconDiffRepository diffs;
    @Autowired ImportReconSourceProfileRepository profiles;
    @Autowired ImportReconRunStore store;
    @Autowired SmartBiPgExcelUploadRepository uploads;
    @Autowired SmartBiDynamicDataRepository dynamicData;
    @Autowired PlatformTransactionManager txManager;

    private final String factory = "F-RECON-" + UUID.randomUUID().toString().substring(0, 8);

    @BeforeEach
    void applyRealMigration() throws Exception {
        jdbc.execute("DROP TABLE IF EXISTS import_recon_diffs, import_recon_runs, import_recon_source_profiles");
        try (Connection c = dataSource.getConnection()) {
            ScriptUtils.executeSqlScript(c, new ClassPathResource("db/flyway/V20261126_01__import_reconciliation.sql"));
        }
        profiles.saveAndFlush(profile(factory, "s".repeat(64), true));
    }

    @AfterEach
    void clean() {
        jdbc.update("DELETE FROM import_recon_diffs WHERE factory_id LIKE 'F-RECON-%'");
        jdbc.update("DELETE FROM import_recon_runs WHERE factory_id LIKE 'F-RECON-%'");
        jdbc.update("DELETE FROM import_recon_source_profiles WHERE factory_id LIKE 'F-RECON-%'");
        jdbc.update("DELETE FROM smart_bi_dynamic_data WHERE factory_id LIKE 'F-RECON-%'");
        jdbc.update("DELETE FROM smart_bi_pg_excel_uploads WHERE factory_id LIKE 'F-RECON-%'");
    }

    private static ImportReconSourceProfile profile(String factoryId, String signature, boolean enabled) {
        ImportReconSourceProfile p = new ImportReconSourceProfile();
        p.setFactoryId(factoryId);
        p.setHeaderSignature(signature);
        p.setRole(ImportReconSourceProfile.Role.OUTPUT_BY_DAY);
        p.setColumnMap(ImportReconEngineContractTest.CAPACITY_MAP);
        p.setIndependent(true);
        p.setEnabled(enabled);
        return p;
    }

    // ---------- 批号长度 (H3): 几十个批号的差异必须能存下, 且按原样读回 ----------

    @Test
    void aDiffWithVeryManyLotsIsStoredWhole() {
        String lots = IntStream.range(0, 400).mapToObj(i -> "261013-TB002-" + i).collect(Collectors.joining(","));
        String runId = enqueuer.enqueue(factory, 1L, ImportReconRun.Trigger.UPLOAD);
        ImportReconEngine.DiffDraft d = new ImportReconEngine.DiffDraft("K-LOTS", ImportReconEngine.RULE_F3,
                LocalDate.of(2026, 10, 13), "TB002", "pt-b", lots, "{\"present\":true}", "{\"present\":false}",
                new BigDecimal("6"), "箱", "[]", "f".repeat(64));

        store.finish(runId, new ImportReconEngine.Result(List.of(d), 1, Set.of(), List.of()));

        assertThat(lots.length()).isGreaterThan(5000);
        assertThat(diffs.findByFactoryIdAndDedupKey(factory, "K-LOTS").orElseThrow().getLotNo()).isEqualTo(lots);
        assertThat(runs.findById(runId).orElseThrow().getStatus()).isEqualTo(ImportReconRun.Status.MEASURED);

        // 两侧都量到且不差 ⇒ 自动关; 又差了 ⇒ 重新打开
        store.finish(runId, new ImportReconEngine.Result(List.of(), 1, Set.of("K-LOTS"), List.of()));
        assertThat(diffs.findByFactoryIdAndDedupKey(factory, "K-LOTS").orElseThrow().getState())
                .isEqualTo(ImportReconDiff.State.AUTO_CLOSED);
        store.finish(runId, new ImportReconEngine.Result(List.of(d), 1, Set.of(), List.of()));
        assertThat(diffs.findByFactoryIdAndDedupKey(factory, "K-LOTS").orElseThrow().getState())
                .isEqualTo(ImportReconDiff.State.OPEN);
    }

    @Test
    void aProfileIsUniquePerFactoryAndHeaderAndOnlyEnabledOnesCount() {
        assertThatThrownBy(() -> profiles.saveAndFlush(profile(factory, "s".repeat(64), true)))
                .hasMessageContaining("uk_import_recon_source_profiles");
        profiles.saveAndFlush(profile(factory, "t".repeat(64), false));
        assertThat(profiles.findByFactoryIdOrderByCreatedAtAsc(factory)).hasSize(2);
        assertThat(profiles.findByFactoryIdAndEnabledTrueAndRoleIn(factory, ImportReconRunStore.ROLES)).hasSize(1);
        assertThat(profiles.existsByFactoryIdAndEnabledTrueAndRoleIn("other", ImportReconRunStore.ROLES)).isFalse();
        assertThat(profiles.findByFactoryIdAndHeaderSignature("other", "s".repeat(64))).isEmpty();
        // JSONB 原样读回, 能解析
        assertThat(ImportReconColumnMap.parse(profiles.findByFactoryIdAndHeaderSignature(factory, "s".repeat(64))
                .orElseThrow().getColumnMap()).kgColumn()).isEqualTo("折合公斤数");
    }

    // ---------- 上传头 / 行 / 解析中 (smartbi 表, 与生产同一份实体映射) ----------

    @Test
    void theUploadQueriesOnlySeeThisFactorysRecentCompletedUploads() {
        String other = factory + "-X";
        Long a = upload(factory, "a.xlsx", UploadStatus.COMPLETED, Map.of("sourceRegion", "12-20"));
        Long b = upload(factory, "b.xlsx", UploadStatus.COMPLETED, null);
        upload(other, "a.xlsx", UploadStatus.COMPLETED, null);
        Long old = upload(factory, "old.xlsx", UploadStatus.COMPLETED, null);
        jdbc.update("UPDATE smart_bi_pg_excel_uploads SET updated_at = NOW() - INTERVAL '300 days', "
                + "created_at = NOW() - INTERVAL '300 days' WHERE id = ?", old);
        upload(factory, "a.xlsx", UploadStatus.PARSING, null);

        LocalDateTime since = LocalDateTime.now().minusDays(180);
        List<Object[]> heads = uploads.findReconHeads(factory, since, 10);
        assertThat(heads).extracting(h -> ((Number) h[0]).longValue()).containsExactly(b, a);
        assertThat(heads.get(1)).containsExactly(a, "a.xlsx", "Sheet1", 3, "12-20", factory);
        assertThat(heads.get(0)[4]).isNull();
        assertThat(uploads.findReconHeads(factory, since, 1)).hasSize(1);

        assertThat(uploads.findFileNames(factory, List.of(a, b))).containsExactlyInAnyOrder("a.xlsx", "b.xlsx");
        assertThat(uploads.findFileNames(other, List.of(a, b))).isEmpty();
        Set<UploadStatus> busy = Set.of(UploadStatus.PARSING, UploadStatus.RETRYING);
        LocalDateTime recent = LocalDateTime.now().minusMinutes(30);
        assertThat(uploads.existsByFactoryIdAndUploadStatusInAndUpdatedAtAfter(factory, busy, recent)).isTrue();
        assertThat(uploads.existsByFactoryIdAndUploadStatusInAndUpdatedAtAfter(other, busy, recent)).isFalse();
        assertThat(uploads.existsByFactoryIdAndUploadStatusInAndUpdatedAtAfterAndFileNameIn(
                factory, busy, recent, List.of("a.xlsx"))).isTrue();
        assertThat(uploads.existsByFactoryIdAndUploadStatusInAndUpdatedAtAfterAndFileNameIn(
                factory, busy, recent, List.of("b.xlsx"))).isFalse();
        assertThat(uploads.existsByFactoryIdAndUploadStatusInAndUpdatedAtAfter(
                factory, busy, LocalDateTime.now().plusMinutes(1))).as("卡死很久的不算").isFalse();

        for (int i = 0; i < 3; i++) {
            SmartBiDynamicData d = new SmartBiDynamicData();
            d.setFactoryId(factory);
            d.setUploadId(a);
            d.setRowIndex(i);
            d.setRowData(Map.of("编码", "TA00" + i));
            dynamicData.saveAndFlush(d);
        }
        var first = dynamicData.findSliceByFactoryIdAndUploadIdOrderByRowIndex(factory, a, PageRequest.of(0, 2));
        assertThat(first.getContent()).extracting(SmartBiDynamicData::getRowIndex).containsExactly(0, 1);
        assertThat(first.hasNext()).isTrue();
        assertThat(dynamicData.findSliceByFactoryIdAndUploadIdOrderByRowIndex(other, a, PageRequest.of(0, 2))).isEmpty();
    }

    private Long upload(String factoryId, String file, UploadStatus status, Map<String, Object> context) {
        SmartBiPgExcelUpload u = new SmartBiPgExcelUpload();
        u.setFactoryId(factoryId);
        u.setFileName(file);
        u.setSheetName("Sheet1");
        u.setRowCount(3);
        u.setUploadStatus(status);
        u.setContextInfo(context);
        return uploads.saveAndFlush(u).getId();
    }

    @Test
    void concurrentEnqueueLeavesExactlyOnePendingRunWithEveryUploadMerged() throws Exception {
        int n = 8;
        ExecutorService pool = Executors.newFixedThreadPool(n);
        CountDownLatch go = new CountDownLatch(1);
        List<Future<String>> fs = new ArrayList<>();
        for (int i = 1; i <= n; i++) {
            long uploadId = i;
            fs.add(pool.submit(() -> {
                go.await();
                return enqueuer.enqueue(factory, uploadId, ImportReconRun.Trigger.UPLOAD);
            }));
        }
        go.countDown();
        List<String> ids = new ArrayList<>();
        for (Future<String> f : fs) ids.add(f.get(60, TimeUnit.SECONDS));
        pool.shutdown();

        assertThat(ids).as("每次入队都成功 (含撞唯一索引后重试)").doesNotContainNull();
        assertThat(ids.stream().distinct().count()).isEqualTo(1);
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM import_recon_runs WHERE factory_id = ? AND status = 'PENDING'",
                Integer.class, factory)).isEqualTo(1);
        String merged = jdbc.queryForObject("SELECT upload_ids::text FROM import_recon_runs WHERE id = ?", String.class, ids.get(0));
        for (int i = 1; i <= n; i++) {
            assertThat(merged).as("上传 %d 没丢", i).containsPattern("(^|[^0-9])" + i + "([^0-9]|$)");
        }
    }

    @Test
    void theDatabaseItselfRefusesASecondPendingRunButAllowsOtherStatuses() {
        insertRun("PENDING");
        assertThatThrownBy(() -> insertRun("PENDING")).hasMessageContaining("uk_import_recon_runs_one_pending");
        insertRun("MEASURED");
        insertRun("RUNNING");
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM import_recon_runs WHERE factory_id = ?",
                Integer.class, factory)).isEqualTo(3);
        // 迁移里的状态 CHECK 也在: 随便写一个状态进不去
        assertThatThrownBy(() -> insertRun("DONE")).isNotNull();
    }

    @Test
    void aLiveDedupKeyIsUniquePerFactoryButASoftDeletedOneDoesNotBlockANewOne() {
        insertDiff("K1");
        assertThatThrownBy(() -> insertDiff("K1")).hasMessageContaining("uk_import_recon_diffs_factory_dedup");
        jdbc.update("UPDATE import_recon_diffs SET deleted_at = NOW() WHERE factory_id = ? AND dedup_key = 'K1'", factory);
        insertDiff("K1");
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM import_recon_diffs WHERE factory_id = ? AND dedup_key = 'K1'",
                Integer.class, factory)).isEqualTo(2);
    }

    /** 实体带 @Where 又带 @Version: 删除必须落成软删 (绑 id、version 两个参数), 不能把行真删掉。 */
    @Test
    void deletingADiffThroughTheRepositoryOnlySoftDeletesIt() {
        insertDiff("K-DEL");
        ImportReconDiff d = diffs.findByFactoryIdAndDedupKey(factory, "K-DEL").orElseThrow();

        diffs.delete(d);

        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM import_recon_diffs WHERE id = ? AND deleted_at IS NOT NULL",
                Integer.class, d.getId())).as("行还在, 且标了删除时间").isEqualTo(1);
        assertThat(diffs.findById(d.getId())).isEmpty();
        assertThat(diffs.findByFactoryIdAndDedupKey(factory, "K-DEL")).isEmpty();

        // 同一个 dedup_key 可以再建一条
        String runId = enqueuer.enqueue(factory, 1L, ImportReconRun.Trigger.UPLOAD);
        store.finish(runId, new ImportReconEngine.Result(List.of(new ImportReconEngine.DiffDraft("K-DEL",
                ImportReconEngine.RULE_F3, LocalDate.of(2026, 10, 13), "TB002", "pt-b", null, "{\"present\":true}",
                "{\"present\":false}", new BigDecimal("6"), "箱", "[]", "f".repeat(64))), 1, Set.of(), List.of()));
        assertThat(diffs.findByFactoryIdAndDedupKey(factory, "K-DEL").orElseThrow().getId()).isNotEqualTo(d.getId());
    }

    /** 带锁查询与认领更新都要在事务里 (生产由 ImportReconRunStore 的 @Transactional 提供)。 */
    @Test
    void newRepositoryQueriesRunOnARealJpaContext() {
        // 不用方法级 @Transactional: 那样 @BeforeEach 的 DROP 会占着表锁, 迁移走另一条连接就互相等死
        new TransactionTemplate(txManager).executeWithoutResult(status -> checkRepositoryQueries());
    }

    private void checkRepositoryQueries() {
        insertRun("PENDING");
        insertDiff("K2");
        assertThat(runs.lockByFactoryIdAndStatus(factory, ImportReconRun.Status.PENDING)).hasSize(1);
        assertThat(runs.findByFactoryIdOrderByStartedAtDesc(factory, PageRequest.of(0, 5))).hasSize(1);
        assertThat(runs.countByFactoryIdAndStatus(factory, ImportReconRun.Status.PENDING)).isEqualTo(1);
        assertThat(diffs.findByFactoryIdAndDedupKey(factory, "K2")).isPresent();
        assertThat(diffs.countByFactoryIdAndState(factory, ImportReconDiff.State.OPEN)).isEqualTo(1);
        LocalDate d = LocalDate.of(2026, 10, 13);
        LocalDate max = LocalDate.of(9999, 12, 31);
        LocalDate min = LocalDate.of(1900, 1, 1);
        var open = ImportReconDiff.State.OPEN;
        assertThat(diffs.search(factory, open, min, max, "", PageRequest.of(0, 5))).hasSize(1);
        assertThat(diffs.search(factory, open, d.plusDays(1), max, "", PageRequest.of(0, 5))).isEmpty();
        assertThat(diffs.search(factory, open, min, max, "NOPE", PageRequest.of(0, 5))).isEmpty();
        assertThat(diffs.search("other", open, min, max, "", PageRequest.of(0, 5))).isEmpty();
        assertThat(diffs.totalsByUnit(factory, open, min, max, "")).hasSize(1);
        assertThat(diffs.totalsByUnit("other", open, min, max, "")).isEmpty();
        assertThat(diffs.findByFactoryIdAndStateAndDedupKeyIn(factory, open, List.of("K2", "K9"))).hasSize(1);
        assertThat(diffs.findByFactoryIdAndStateAndDedupKeyIn("other", open, List.of("K2"))).isEmpty();
        LocalDateTime settled = LocalDateTime.now().plusMinutes(1);
        assertThat(runs.findByStatusAndUpdatedAtLessThanEqualOrderByStartedAtAsc(
                ImportReconRun.Status.PENDING, settled, PageRequest.of(0, 50))).isNotEmpty();
        String id = runs.findByFactoryIdOrderByStartedAtDesc(factory, PageRequest.of(0, 1)).get(0).getId();
        assertThat(runs.claim(id, LocalDateTime.now().minusDays(1))).as("还没静默").isZero();
        assertThat(runs.claim(id, settled)).isEqualTo(1);
        assertThat(runs.claim(id, settled)).as("已认领不能再认领").isZero();
        assertThat(runs.findByIdAndFactoryId(id, "other")).isEmpty();
        assertThat(runs.findByStatusAndUpdatedAtBefore(ImportReconRun.Status.RUNNING,
                LocalDateTime.now().plusMinutes(1))).extracting(ImportReconRun::getId).contains(id);
    }

    private void insertRun(String status) {
        jdbc.update("INSERT INTO import_recon_runs (id, factory_id, trigger_source, status) VALUES (?, ?, 'UPLOAD', ?)",
                UUID.randomUUID().toString(), factory, status);
    }

    private void insertDiff(String dedupKey) {
        jdbc.update("INSERT INTO import_recon_diffs (id, factory_id, dedup_key, rule, biz_date, side_a, side_b, "
                        + "value_fingerprint, first_run_id, last_run_id) VALUES (?, ?, ?, 'F3', ?, '{}'::jsonb, '{}'::jsonb, 'fp', 'r', 'r')",
                UUID.randomUUID().toString(), factory, dedupKey, LocalDate.of(2026, 10, 13));
    }
}
