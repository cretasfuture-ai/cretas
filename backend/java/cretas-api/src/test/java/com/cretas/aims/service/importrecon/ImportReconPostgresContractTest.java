package com.cretas.aims.service.importrecon;

import com.cretas.aims.entity.importrecon.ImportReconDiff;
import com.cretas.aims.entity.importrecon.ImportReconRun;
import com.cretas.aims.integration.DisposablePostgresTargetGuard;
import com.cretas.aims.repository.importrecon.ImportReconDiffRepository;
import com.cretas.aims.repository.importrecon.ImportReconRunRepository;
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
import java.time.LocalDate;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;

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
@EnableJpaRepositories(basePackages = "com.cretas.aims.repository.importrecon")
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
    @Autowired PlatformTransactionManager txManager;

    private final String factory = "F-RECON-" + UUID.randomUUID().toString().substring(0, 8);

    @BeforeEach
    void applyRealMigration() throws Exception {
        jdbc.execute("DROP TABLE IF EXISTS import_recon_diffs, import_recon_runs, import_recon_source_profiles");
        try (Connection c = dataSource.getConnection()) {
            ScriptUtils.executeSqlScript(c, new ClassPathResource("db/flyway/V20261126_01__import_reconciliation.sql"));
        }
    }

    @AfterEach
    void clean() {
        jdbc.update("DELETE FROM import_recon_diffs WHERE factory_id LIKE 'F-RECON-%'");
        jdbc.update("DELETE FROM import_recon_runs WHERE factory_id LIKE 'F-RECON-%'");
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
        assertThat(diffs.findByFactoryIdAndStateOrderByBizDateDescProductCodeAsc(
                factory, ImportReconDiff.State.OPEN, PageRequest.of(0, 5))).hasSize(1);
        String id = runs.findByFactoryIdOrderByStartedAtDesc(factory, PageRequest.of(0, 1)).get(0).getId();
        assertThat(runs.claim(id, java.time.LocalDateTime.now())).isEqualTo(1);
        assertThat(runs.claim(id, java.time.LocalDateTime.now())).as("已认领不能再认领").isZero();
        assertThat(runs.findByIdAndFactoryId(id, "other")).isEmpty();
        assertThat(runs.findByStatusAndUpdatedAtBefore(ImportReconRun.Status.RUNNING,
                java.time.LocalDateTime.now().plusMinutes(1))).extracting(ImportReconRun::getId).contains(id);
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
