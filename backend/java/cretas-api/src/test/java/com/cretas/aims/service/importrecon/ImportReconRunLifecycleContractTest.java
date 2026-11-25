package com.cretas.aims.service.importrecon;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import com.cretas.aims.entity.ProductType;
import com.cretas.aims.entity.importrecon.ImportReconDiff;
import com.cretas.aims.entity.importrecon.ImportReconRun;
import com.cretas.aims.entity.importrecon.ImportReconSourceProfile;
import com.cretas.aims.exception.BusinessException;
import com.cretas.aims.repository.ProductTypeRepository;
import com.cretas.aims.repository.importrecon.ImportReconDiffRepository;
import com.cretas.aims.repository.importrecon.ImportReconRunRepository;
import com.cretas.aims.repository.importrecon.ImportReconSourceProfileRepository;
import com.cretas.aims.scheduler.ImportReconWorker;
import com.cretas.aims.service.importrecon.ImportReconEngineContractTest.Raw;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.autoconfigure.domain.EntityScan;
import org.springframework.boot.test.autoconfigure.jdbc.AutoConfigureTestDatabase;
import org.springframework.boot.test.autoconfigure.orm.jpa.DataJpaTest;
import org.springframework.boot.test.context.TestConfiguration;
import org.springframework.boot.test.mock.mockito.MockBean;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Import;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.data.domain.PageRequest;
import org.springframework.data.jpa.repository.config.EnableJpaRepositories;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionTemplate;

import java.math.BigDecimal;
import java.sql.SQLException;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Collection;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.function.Predicate;
import java.util.stream.Collectors;

import static com.cretas.aims.service.importrecon.ImportReconEngineContractTest.CAPACITY_MAP;
import static com.cretas.aims.service.importrecon.ImportReconEngineContractTest.WEEKLY_MAP;
import static com.cretas.aims.service.importrecon.ImportReconEngineContractTest.capacity13;
import static com.cretas.aims.service.importrecon.ImportReconEngineContractTest.capacity14;
import static com.cretas.aims.service.importrecon.ImportReconEngineContractTest.row;
import static com.cretas.aims.service.importrecon.ImportReconEngineContractTest.rows;
import static com.cretas.aims.service.importrecon.ImportReconEngineContractTest.weekly;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.when;

/**
 * 导入对账的运行生命周期 (B468 S1): 配置来源 → 入队 → Worker 认领执行 → 差异 / 运行记录落库, 在真实 JPA 映射上跑 (H2)。
 *
 * <p>读 smartbi 来源的 loader 换成内存桩 (上传在另一个库), 其余 (配置、入队、认领、引擎、upsert、读接口) 全是真实代码。
 * 不开测试事务 (NOT_SUPPORTED): REQUIRES_NEW / 认领要求前一步已真正提交。每个用例用独一无二的厂号并自己清理。
 */
@DataJpaTest(showSql = false)
@AutoConfigureTestDatabase(replace = AutoConfigureTestDatabase.Replace.NONE)
@ActiveProfiles("test")
@EntityScan(basePackages = "com.cretas.aims.entity")
@EnableJpaRepositories(basePackages = "com.cretas.aims.repository.importrecon")
@Import({ImportReconService.class, ImportReconProfileService.class, ImportReconRunStore.class, ImportReconEnqueuer.class,
        ImportReconWorker.class, ImportReconRunLifecycleContractTest.Fake.class})
@Transactional(propagation = Propagation.NOT_SUPPORTED)
class ImportReconRunLifecycleContractTest {

    /** 内存里的 smartbi 库: 按厂存上传, 记下每次读了什么。 */
    static class FakeLoader implements ImportReconSourceLoader {
        final Map<String, List<Raw>> files = new HashMap<>();
        /** 上传头写的行数之外真正给出多少行 (循环重复)。 */
        final Map<Long, Integer> deliver = new HashMap<>();
        final List<String> calls = new ArrayList<>();
        final List<Long> read = new ArrayList<>();
        LocalDateTime since;
        boolean inFlight;
        Collection<Long> inFlightAskedFor;
        RuntimeException failure;

        void reset() {
            files.clear();
            deliver.clear();
            calls.clear();
            read.clear();
            inFlight = false;
            failure = null;
        }

        private List<ImportReconEngine.Row> rowsOf(String factoryId, long id) {
            return files.getOrDefault(factoryId, List.of()).stream().filter(r -> r.head().uploadId() == id)
                    .map(Raw::rows).findFirst().orElse(List.of());
        }

        @Override
        public List<ImportReconEngine.Head> heads(String factoryId, LocalDateTime since, int max) {
            calls.add("heads");
            this.since = since;
            if (failure != null) throw failure;
            return files.getOrDefault(factoryId, List.of()).stream().map(Raw::head).limit(max).toList();
        }

        @Override
        public List<ImportReconEngine.Row> sample(String factoryId, long uploadId, int n) {
            calls.add("sample");
            return rowsOf(factoryId, uploadId).stream().limit(n).toList();
        }

        @Override
        public void readRows(String factoryId, long uploadId, Predicate<List<ImportReconEngine.Row>> sink) {
            calls.add("readRows");
            read.add(uploadId);
            List<ImportReconEngine.Row> rows = rowsOf(factoryId, uploadId);
            if (!deliver.containsKey(uploadId)) {
                sink.test(rows);
                return;
            }
            for (int left = deliver.get(uploadId); left > 0; left -= rows.size()) {
                if (!sink.test(rows)) return;
            }
        }

        @Override
        public boolean hasInFlight(String factoryId, Collection<Long> uploadIds, LocalDateTime updatedAfter) {
            inFlightAskedFor = uploadIds;
            return inFlight;
        }
    }

    @TestConfiguration
    static class Fake {
        @Bean
        FakeLoader fakeLoader() {
            return new FakeLoader();
        }
    }

    private static final ObjectMapper JSON = new ObjectMapper();

    @Autowired FakeLoader loader;
    @Autowired ImportReconEnqueuer enqueuer;
    @Autowired ImportReconWorker worker;
    @Autowired ImportReconService service;
    @Autowired ImportReconProfileService profileService;
    @Autowired ImportReconRunStore store;
    @Autowired ImportReconRunRepository runs;
    @Autowired ImportReconDiffRepository diffs;
    @Autowired ImportReconSourceProfileRepository profiles;
    @Autowired JdbcTemplate jdbc;
    @Autowired PlatformTransactionManager txManager;
    @MockBean ProductTypeRepository products;

    private final String factory = "F-RECON-" + UUID.randomUUID().toString().substring(0, 8);
    private final String otherFactory = "F-RECON-" + UUID.randomUUID().toString().substring(0, 8);

    @BeforeEach
    void setUp() {
        loader.reset();
        List<ProductType> catalog = List.of(product("pt-a", "TA001", "5.32"), product("pt-b", "TB002", "4.2"));
        when(products.findByFactoryId(any())).thenReturn(catalog);
    }

    @AfterEach
    void clean() {
        jdbc.update("DELETE FROM import_recon_diffs WHERE factory_id LIKE 'F-RECON-%'");
        jdbc.update("DELETE FROM import_recon_runs WHERE factory_id LIKE 'F-RECON-%'");
        jdbc.update("DELETE FROM import_recon_source_profiles WHERE factory_id LIKE 'F-RECON-%'");
    }

    private static ProductType product(String id, String code, String kgPerBox) {
        ProductType p = new ProductType();
        p.setId(id);
        p.setCode(code);
        p.setName(code);
        p.setUnit("kg");
        p.setBoxConversionCoefficient(new BigDecimal(kgPerBox));
        return p;
    }

    private void uploads(Raw... raws) {
        loader.files.put(factory, List.of(raws));
    }

    private static JsonNode json(String s) {
        try {
            return JSON.readTree(s);
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    private ImportReconSourceProfile save(String factoryId, long uploadId, String role, String map, Boolean independent,
                                          Boolean enabled) {
        return profileService.save(factoryId,
                new ImportReconProfileService.SaveRequest(uploadId, role, json(map), independent, enabled));
    }

    /** 走真实的保存入口配置两份来源 (按一次真实上传的表头)。 */
    private void configure(String factoryId) {
        List<Raw> before = loader.files.get(factoryId);
        loader.files.put(factoryId, List.of(weekly(9001), capacity13(9002, true)));
        save(factoryId, 9001, "OUTPUT_BY_LOT", WEEKLY_MAP, true, true);
        save(factoryId, 9002, "OUTPUT_BY_DAY", CAPACITY_MAP, true, true);
        if (before == null) loader.files.remove(factoryId);
        else loader.files.put(factoryId, before);
        loader.calls.clear();
    }

    private ImportReconRun lastRun(String factoryId) {
        return runs.findByFactoryIdOrderByStartedAtDesc(factoryId, PageRequest.of(0, 1)).get(0);
    }

    /** 静默期已过的一轮。 */
    private int drain() {
        return worker.drainOnce(LocalDateTime.now().plusMinutes(2));
    }

    private ImportReconRun uploadAndRun(long uploadId) {
        String id = enqueuer.enqueue(factory, uploadId, ImportReconRun.Trigger.UPLOAD);
        assertThat(id).isNotNull();
        drain();
        return runs.findById(id).orElseThrow();
    }

    private List<ImportReconDiff> open() {
        return service.listDiffs(factory, ImportReconDiff.State.OPEN, null, null, null);
    }

    private static int codeOf(Throwable e) {
        return ((BusinessException) e).getCode();
    }

    // ---------- 验收 1 / 6: 两份文件 → 恰 1 条; 重传两次不重复 ----------

    @Test
    void twoUploadsGiveOneDiffAndReUploadingTwiceNeverDuplicatesIt() {
        configure(factory);
        uploads(weekly(1), capacity13(2, false), capacity14(3));

        // 多 sheet 上传: 两个 uploadId 入队, 合并成同一条 PENDING
        String r1 = enqueuer.enqueue(factory, 1L, ImportReconRun.Trigger.UPLOAD);
        String r2 = enqueuer.enqueue(factory, 2L, ImportReconRun.Trigger.UPLOAD);
        String r3 = enqueuer.enqueue(factory, 2L, ImportReconRun.Trigger.UPLOAD);
        assertThat(r1).isNotNull().isEqualTo(r2).isEqualTo(r3);
        assertThat(runs.countByFactoryIdAndStatus(factory, ImportReconRun.Status.PENDING)).isEqualTo(1);
        assertThat(runs.findById(r1).orElseThrow().getUploadIds().replace(" ", "")).isEqualTo("[1,2]");

        assertThat(drain()).isEqualTo(1);

        ImportReconRun run = lastRun(factory);
        assertThat(run.getStatus()).isEqualTo(ImportReconRun.Status.MEASURED);
        assertThat(run.getComparedCount()).isEqualTo(3);
        assertThat(run.getFoundCount()).isEqualTo(1);
        assertThat(run.getFinishedAt()).isNotNull();
        assertThat(open()).hasSize(1);
        ImportReconDiff d = open().get(0);
        assertThat(d.getProductCode()).isEqualTo("TA001");
        assertThat(d.getBizDate()).isEqualTo(LocalDate.of(2026, 10, 13));
        assertThat(d.getDiffValue().abs()).isEqualByComparingTo("26.6");
        assertThat(d.getUnit()).isEqualTo("kg");
        assertThat(d.getFirstRunId()).isEqualTo(run.getId());
        assertThat(d.getSideA() + d.getSideB()).contains("周生产表.xlsx", "产能分析表.xlsx", "261013-TA001");
        assertThat(d.getCauses()).isEqualTo("[]");

        // 周生产表被重传两次 (新 uploadId), 每次都重新入队、重新跑; 旧版本连读都不读
        for (long id : new long[]{11, 12}) {
            uploads(weekly(1), capacity13(2, false), capacity14(3), weekly(id));
            loader.read.clear();
            uploadAndRun(id);
            assertThat(loader.read).containsExactlyInAnyOrder(2L, 3L, id);
        }

        assertThat(open()).hasSize(1);
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM import_recon_diffs WHERE factory_id = ?",
                Integer.class, factory)).isEqualTo(1);
        assertThat(runs.findByFactoryIdOrderByStartedAtDesc(factory, PageRequest.of(0, 10))).hasSize(3);
        assertThat(open().get(0).getFirstRunId()).isEqualTo(run.getId());
        assertThat(open().get(0).getLastRunId()).isEqualTo(lastRun(factory).getId());
    }

    // ---------- 验收 2 / 3 ----------

    @Test
    void whenTheSecondFileIsComplete_noDiffs_andTheRunIsMeasuredWithComparisons() {
        configure(factory);
        uploads(weekly(1), capacity13(2, true), capacity14(3));
        ImportReconRun run = uploadAndRun(2);
        assertThat(run.getStatus()).isEqualTo(ImportReconRun.Status.MEASURED);
        assertThat(run.getComparedCount()).isGreaterThan(0);
        assertThat(run.getFoundCount()).isZero();
        assertThat(open()).isEmpty();
    }

    @Test
    void aSingleUploadIsNotMeasured() {
        configure(factory);
        uploads(weekly(1));
        ImportReconRun run = uploadAndRun(1);
        assertThat(run.getStatus()).isEqualTo(ImportReconRun.Status.NOT_MEASURED);
        assertThat(run.getComparedCount()).isZero();
        assertThat(run.getNotMeasured()).contains("NO_COUNTERPART");
        assertThat(open()).isEmpty();
    }

    @Test
    void somethingUnmeasuredMakesTheRunPartialNotMeasured() {
        configure(factory);
        uploads(weekly(1), capacity14(3));   // 10-13 只有周表有
        ImportReconRun run = runs.findById(service.triggerManual(factory, null, null)).orElseThrow();
        drain();
        run = runs.findById(run.getId()).orElseThrow();
        assertThat(run.getComparedCount()).isEqualTo(1);
        assertThat(run.getStatus()).isEqualTo(ImportReconRun.Status.PARTIAL);
        assertThat(run.getNotMeasured()).contains("ONE_SIDED_DATE");
    }

    // ---------- 默认关: 没有配置就不入队、不读任何数据 ----------

    @Test
    void aFactoryWithoutAnEnabledProfileIsNeverQueuedAndNothingIsRead() {
        uploads(weekly(1), capacity13(2, false), capacity14(3));
        configure(otherFactory);   // 别厂的配置不算
        assertThat(enqueuer.enqueue(factory, 1L, ImportReconRun.Trigger.UPLOAD)).isNull();
        // 停用的、S1 不核的角色也不算
        save(factory, 1, "OUTPUT_BY_LOT", WEEKLY_MAP, true, false);
        ImportReconSourceProfile plan = new ImportReconSourceProfile();
        plan.setFactoryId(factory);
        plan.setHeaderSignature("p".repeat(64));
        plan.setRole(ImportReconSourceProfile.Role.PLAN);
        plan.setColumnMap(WEEKLY_MAP);
        plan.setIndependent(true);
        plan.setEnabled(true);
        profiles.saveAndFlush(plan);
        assertThat(enqueuer.enqueue(factory, 1L, ImportReconRun.Trigger.UPLOAD)).isNull();
        assertThatThrownBy(() -> service.triggerManual(factory, null, null))
                .satisfies(e -> assertThat(codeOf(e)).isEqualTo(400));

        loader.calls.clear();
        drain();
        assertThat(runs.findByFactoryIdOrderByStartedAtDesc(factory, PageRequest.of(0, 5))).isEmpty();
        assertThat(loader.calls).isEmpty();
        // 阳性对照: 配好的那家厂照常入队
        assertThat(enqueuer.enqueue(otherFactory, 1L, ImportReconRun.Trigger.UPLOAD)).isNotNull();
    }

    @Test
    void ifTheProfilesAreTurnedOffAfterQueuing_theRunReadsNothingAndSaysWhy() {
        configure(factory);
        uploads(weekly(1), capacity13(2, false), capacity14(3));
        String id = enqueuer.enqueue(factory, 1L, ImportReconRun.Trigger.UPLOAD);
        jdbc.update("UPDATE import_recon_source_profiles SET enabled = FALSE WHERE factory_id = ?", factory);
        drain();
        ImportReconRun run = runs.findById(id).orElseThrow();
        assertThat(run.getStatus()).isEqualTo(ImportReconRun.Status.NOT_MEASURED);
        assertThat(run.getNotMeasured()).contains("NO_PROFILE");
        assertThat(loader.calls).isEmpty();
    }

    @Test
    void anEmptyProductCatalogIsCheckedBeforeAnyRowIsRead() {
        configure(factory);
        when(products.findByFactoryId(any())).thenReturn(List.of());
        uploads(weekly(1), capacity13(2, false));
        ImportReconRun run = uploadAndRun(1);
        assertThat(run.getStatus()).isEqualTo(ImportReconRun.Status.NOT_MEASURED);
        assertThat(run.getNotMeasured()).contains("NO_CATALOG");
        assertThat(loader.calls).isEmpty();
    }

    // ---------- H1: 表头没配置的文件不参与 (P2 / P8) ----------

    private static Raw sales(long id) {
        return Raw.of(id, "销售出库.xlsx", "2026年10月13日", rows(
                row("日期", "2026-10-13", "编码", "TA001", "出库箱数", 7, "单价", 28.53),
                row("日期", "2026-10-13", "编码", "TB002", "出库箱数", 900, "单价", 28.53)));
    }

    @Test
    void p2_aSalesSheetWithTheSameCodesNeverEntersTheComparison() {
        configure(factory);
        uploads(weekly(1), capacity13(2, true), capacity14(3), sales(4));
        ImportReconRun run = uploadAndRun(1);
        assertThat(run.getStatus()).isEqualTo(ImportReconRun.Status.MEASURED);
        assertThat(run.getFoundCount()).isZero();
        assertThat(loader.read).doesNotContain(4L);
    }

    @Test
    void p8_whenTheTriggeringUploadItselfIsNotAConfiguredSource_theRunSaysSo() {
        configure(factory);
        uploads(weekly(1), capacity13(2, false), capacity14(3), sales(4));
        ImportReconRun run = uploadAndRun(4);
        assertThat(run.getStatus()).isEqualTo(ImportReconRun.Status.NOT_MEASURED);
        assertThat(run.getNotMeasured()).contains("HEADER_UNMATCHED").contains("销售出库.xlsx");
        assertThat(open()).isEmpty();
    }

    @Test
    void aSourceMarkedNotIndependentIsNotComparedAndSaysSo() {
        configure(factory);
        uploads(weekly(1), capacity13(2, false), capacity14(3));
        save(factory, 2, "OUTPUT_BY_DAY", CAPACITY_MAP, false, true);
        ImportReconRun run = uploadAndRun(1);
        assertThat(run.getStatus()).isEqualTo(ImportReconRun.Status.NOT_MEASURED);
        assertThat(run.getNotMeasured()).contains("NOT_INDEPENDENT");
    }

    @Test
    void aTriggeringUploadThatIsGoneIsReported() {
        configure(factory);
        uploads(weekly(1), capacity13(2, false), capacity14(3));
        ImportReconRun run = uploadAndRun(77);
        assertThat(run.getStatus()).isEqualTo(ImportReconRun.Status.NOT_MEASURED);
        assertThat(run.getNotMeasured()).contains("TRIGGER_MISSING").contains("upload#77");
    }

    @Test
    void twoProductsWhoseCodesCollideAfterNormalisingAreBothLeftOut() {
        when(products.findByFactoryId(any())).thenReturn(List.of(
                product("pt-a", "TA001", "5.32"), product("pt-a2", "ta 001", "9.9"), product("pt-b", "TB002", "4.2")));
        assertThat(service.catalog(factory)).containsOnlyKeys("TB002");
    }

    // ---------- H5: 读多少有上限 ----------

    private static Raw weeklyNamed(long id, String file, String sheet, int rowCount) {
        return new Raw(new ImportReconEngine.Head(id, file, sheet, rowCount, null), weekly(id).rows());
    }

    @Test
    void anOversizedSheetIsNotReadAndAHeadThatUnderstatesItsRowsIsCutOff() {
        configure(factory);
        uploads(weeklyNamed(1, "大表.xlsx", "x", ImportReconSourceLoader.MAX_ROWS + 1),
                weeklyNamed(2, "虚报.xlsx", "x", 3), capacity13(3, true));
        loader.deliver.put(2L, 1_000_000);
        ImportReconRun run = runs.findById(service.triggerManual(factory, null, null)).orElseThrow();
        drain();
        run = runs.findById(run.getId()).orElseThrow();
        assertThat(run.getStatus()).isEqualTo(ImportReconRun.Status.NOT_MEASURED);
        assertThat(json(run.getNotMeasured()).get(0).get("code").asText()).isEqualTo("TOO_LARGE");
        assertThat(json(run.getNotMeasured()).get(0).get("count").asInt()).isEqualTo(2);
        assertThat(loader.read).doesNotContain(1L).contains(2L, 3L);
    }

    @Test
    void theTotalRowBudgetStopsReadingAndSaysWhichSheetsWereNotMeasured() {
        configure(factory);
        List<Raw> many = new ArrayList<>();
        int each = ImportReconSourceLoader.MAX_ROWS - 2;   // 样本 3 行一循环, 留出余量
        int fit = ImportReconSourceLoader.ROW_BUDGET / each;
        for (int i = 1; i <= fit + 2; i++) {
            many.add(weeklyNamed(i, "w" + i + ".xlsx", "x", each));
            loader.deliver.put((long) i, each);
        }
        loader.files.put(factory, many);
        ImportReconRun run = runs.findById(service.triggerManual(factory, null, null)).orElseThrow();
        drain();
        run = runs.findById(run.getId()).orElseThrow();
        assertThat(loader.read).hasSize(fit);
        assertThat(run.getNotMeasured()).contains("BUDGET");
    }

    @Test
    void theSheetCapKeepsTheTriggeringUploadAndOnlyRecentUploadsAreAskedFor() {
        configure(factory);
        List<Raw> many = new ArrayList<>();
        for (int i = 1; i <= ImportReconSourceLoader.MAX_SHEETS + 5; i++) {
            many.add(weeklyNamed(i, "w" + i + ".xlsx", "x", 3));
        }
        loader.files.put(factory, many);
        ImportReconRun run = uploadAndRun(1);   // 最旧的那张才是这次触发的
        assertThat(loader.read).hasSize(ImportReconSourceLoader.MAX_SHEETS).contains(1L).doesNotContain(2L, 6L);
        JsonNode first = json(run.getNotMeasured()).get(0);
        assertThat(first.get("code").asText()).isEqualTo("TRUNCATED");
        assertThat(first.get("count").asInt()).isEqualTo(5);
        assertThat(loader.since).isBetween(LocalDateTime.now().minusDays(181), LocalDateTime.now().minusDays(179));
    }

    // ---------- 验收 8 / M13: 失败落 FAILED, 原文不外泄 ----------

    @Test
    void whenTheComparisonItselfFails_theRunIsFailedWithAFixedReason_andNoDetailLeaksIntoLogOrRow() {
        configure(factory);
        loader.failure = new DataIntegrityViolationException("could not execute statement [客户单价 28.53]",
                new SQLException("ERROR: value too long. Detail: 客户单价 28.53", "22001"));
        Logger log = (Logger) LoggerFactory.getLogger(ImportReconService.class);
        ListAppender<ILoggingEvent> app = new ListAppender<>();
        app.start();
        log.addAppender(app);
        String runId;
        try {
            runId = enqueuer.enqueue(factory, 1L, ImportReconRun.Trigger.UPLOAD);
            assertThat(runId).as("入队本身成功, 上传不受影响").isNotNull();
            drain();
        } finally {
            log.detachAppender(app);
        }

        ImportReconRun run = runs.findById(runId).orElseThrow();
        assertThat(run.getStatus()).isEqualTo(ImportReconRun.Status.FAILED);
        assertThat(run.getNotMeasured()).contains("FAILED").doesNotContain("28.53", "statement");
        assertThat(run.getFinishedAt()).isNotNull();
        assertThat(open()).isEmpty();
        String logged = app.list.stream().map(ILoggingEvent::getFormattedMessage).collect(Collectors.joining("\n"));
        assertThat(logged).contains(runId, "DataIntegrityViolationException", "22001").doesNotContain("28.53");
        assertThat(app.list).allMatch(e -> e.getThrowableProxy() == null);
    }

    @Test
    void aRunStuckInRunningTooLongIsMarkedFailed_aFreshOneIsLeftAlone() {
        String stuck = running();
        String fresh = running();
        jdbc.update("UPDATE import_recon_runs SET updated_at = ? WHERE id = ?", LocalDateTime.now().minusHours(2), stuck);
        worker.drainOnce();
        assertThat(runs.findById(stuck).orElseThrow().getStatus()).isEqualTo(ImportReconRun.Status.FAILED);
        assertThat(runs.findById(stuck).orElseThrow().getNotMeasured()).contains("STALE");
        assertThat(runs.findById(fresh).orElseThrow().getStatus()).isEqualTo(ImportReconRun.Status.RUNNING);
    }

    private String running() {
        ImportReconRun r = new ImportReconRun();
        r.setFactoryId(factory);
        r.setTriggerSource(ImportReconRun.Trigger.UPLOAD);
        r.setStatus(ImportReconRun.Status.RUNNING);
        return runs.saveAndFlush(r).getId();
    }

    // ---------- M8: 静默期 / 还在解析 ----------

    @Test
    void p19_aRunIsNotClaimedBeforeTheUploadHasBeenQuietForAMinute() {
        configure(factory);
        uploads(weekly(1), capacity13(2, false), capacity14(3));
        String id = enqueuer.enqueue(factory, 1L, ImportReconRun.Trigger.UPLOAD);
        LocalDateTime now = LocalDateTime.now();
        assertThat(worker.drainOnce(now.plusSeconds(50))).isZero();
        assertThat(runs.findById(id).orElseThrow().getStatus()).isEqualTo(ImportReconRun.Status.PENDING);
        assertThat(worker.drainOnce(now.plusSeconds(70))).isEqualTo(1);
        assertThat(runs.findById(id).orElseThrow().getStatus()).isEqualTo(ImportReconRun.Status.MEASURED);
    }

    @Test
    void mergingAnotherSheetRestartsTheQuietPeriod() {
        configure(factory);
        String id = enqueuer.enqueue(factory, 1L, ImportReconRun.Trigger.UPLOAD);
        LocalDateTime old = LocalDateTime.now().minusMinutes(10);
        jdbc.update("UPDATE import_recon_runs SET updated_at = ? WHERE id = ?", old, id);
        assertThat(store.settledRunIds(LocalDateTime.now().minusSeconds(60), 10)).contains(id);
        enqueuer.enqueue(factory, 1L, ImportReconRun.Trigger.UPLOAD);   // 同一个 id 再来一次也算动静
        assertThat(store.settledRunIds(LocalDateTime.now().minusSeconds(60), 10)).doesNotContain(id);
        assertThat(store.claim(id, LocalDateTime.now().minusSeconds(60))).as("选中之后又合并了 ⇒ 认领不到").isFalse();
        assertThat(store.claim(id, LocalDateTime.now().plusSeconds(1))).isTrue();
        assertThat(store.claim(id, LocalDateTime.now().plusSeconds(1))).as("已认领的不能再认领").isFalse();
    }

    @Test
    void whileASheetOfTheSameFileIsStillParsingTheRunWaits() {
        configure(factory);
        uploads(weekly(1), capacity13(2, true), capacity14(3));
        String id = enqueuer.enqueue(factory, 2L, ImportReconRun.Trigger.UPLOAD);
        loader.inFlight = true;
        assertThat(drain()).isZero();
        assertThat(loader.inFlightAskedFor).containsExactly(2L);
        assertThat(runs.findById(id).orElseThrow().getStatus()).isEqualTo(ImportReconRun.Status.PENDING);
        assertThat(loader.calls).isEmpty();
        loader.inFlight = false;
        assertThat(drain()).isEqualTo(1);
        assertThat(runs.findById(id).orElseThrow().getStatus()).isEqualTo(ImportReconRun.Status.MEASURED);
    }

    // ---------- M8: 自动关只有「两侧都量到且不差」一种 ----------

    @Test
    void aDiffClosesItselfOnlyWhenBothSidesAreMeasuredAndAgree_andReopensIfItDiffersAgain() {
        configure(factory);
        uploads(weekly(1), capacity13(2, false), capacity14(3));
        uploadAndRun(2);
        String diffId = open().get(0).getId();

        // 另一份来源没了 (没量到): 不许关
        uploads(weekly(1));
        assertThat(uploadAndRun(1).getAutoClosedCount()).isZero();
        assertThat(open()).hasSize(1);

        // 对方补上, 两侧一致: 关
        uploads(weekly(1), capacity13(12, true), capacity14(3));
        ImportReconRun closing = uploadAndRun(12);
        assertThat(closing.getAutoClosedCount()).isEqualTo(1);
        assertThat(open()).isEmpty();
        ImportReconDiff closed = diffs.findById(diffId).orElseThrow();
        assertThat(closed.getState()).isEqualTo(ImportReconDiff.State.AUTO_CLOSED);
        assertThat(closed.getLastRunId()).isEqualTo(closing.getId());

        // 又差了: 同一条重新打开, 不新建
        uploads(weekly(1), capacity13(22, false), capacity14(3));
        uploadAndRun(22);
        assertThat(open()).extracting(ImportReconDiff::getId).containsExactly(diffId);
    }

    @Test
    void autoClosingNeverTouchesAnotherFactorysDiffWithTheSameKey() {
        configure(factory);
        uploads(weekly(1), capacity13(2, false), capacity14(3));
        uploadAndRun(2);
        ImportReconDiff mine = open().get(0);
        String otherId = insertDiff(otherFactory, mine.getDedupKey(), mine.getBizDate(), "TA001", "1");
        uploads(weekly(1), capacity13(12, true), capacity14(3));
        uploadAndRun(12);
        assertThat(diffs.findById(mine.getId()).orElseThrow().getState()).isEqualTo(ImportReconDiff.State.AUTO_CLOSED);
        assertThat(diffs.findById(otherId).orElseThrow().getState()).isEqualTo(ImportReconDiff.State.OPEN);
    }

    // ---------- M2: 合并取并集 ----------

    @Test
    void mergingAnUploadIntoAWindowedManualRunKeepsAllSourcesAndDropsTheWindow() {
        configure(factory);
        LocalDate d = LocalDate.of(2026, 10, 1);
        String id = service.triggerManual(factory, d, d);
        assertThat(enqueuer.enqueue(factory, 5L, ImportReconRun.Trigger.UPLOAD)).isEqualTo(id);
        ImportReconRun r = runs.findById(id).orElseThrow();
        assertThat(r.getUploadIds().replace(" ", "")).as("全部来源不许缩成一个上传").isEqualTo("[]");
        assertThat(r.getDateFrom()).isNull();
        assertThat(r.getDateTo()).isNull();
        assertThat(r.getTriggerSource()).isEqualTo(ImportReconRun.Trigger.MANUAL);
    }

    @Test
    void mergingAManualRunIntoAQueuedUploadCoversEverythingWithoutAWindow() {
        configure(factory);
        String id = enqueuer.enqueue(factory, 5L, ImportReconRun.Trigger.UPLOAD);
        assertThat(service.triggerManual(factory, LocalDate.of(2026, 10, 14), LocalDate.of(2026, 10, 14))).isEqualTo(id);
        ImportReconRun r = runs.findById(id).orElseThrow();
        assertThat(r.getUploadIds().replace(" ", "")).isEqualTo("[]");
        assertThat(r.getDateFrom()).as("已排队的上传没有窗口, 合并后也不许有").isNull();
        assertThat(r.getDateTo()).isNull();
    }

    @Test
    void twoManualWindowsMergeIntoTheirUnion() {
        configure(factory);
        String id = service.triggerManual(factory, LocalDate.of(2026, 10, 10), LocalDate.of(2026, 10, 12));
        service.triggerManual(factory, LocalDate.of(2026, 10, 14), LocalDate.of(2026, 10, 16));
        ImportReconRun r = runs.findById(id).orElseThrow();
        assertThat(r.getDateFrom()).isEqualTo(LocalDate.of(2026, 10, 10));
        assertThat(r.getDateTo()).isEqualTo(LocalDate.of(2026, 10, 16));
        service.triggerManual(factory, null, LocalDate.of(2026, 10, 11));
        r = runs.findById(id).orElseThrow();
        assertThat(r.getDateFrom()).isNull();
        assertThat(r.getDateTo()).isEqualTo(LocalDate.of(2026, 10, 16));
    }

    @Test
    void manualRunCoversAllSourcesWithinTheDateWindow() {
        configure(factory);
        uploads(weekly(1), capacity13(2, false), capacity14(3));
        String id = service.triggerManual(factory, LocalDate.of(2026, 10, 14), LocalDate.of(2026, 10, 14));
        assertThatThrownBy(() -> service.triggerManual(factory, LocalDate.of(2026, 10, 15), LocalDate.of(2026, 10, 1)))
                .isInstanceOf(BusinessException.class);
        drain();
        ImportReconRun run = runs.findById(id).orElseThrow();
        assertThat(run.getTriggerSource()).isEqualTo(ImportReconRun.Trigger.MANUAL);
        // 窗口只含 10-14: 10-13 那条 26.6kg 不在窗口里, 不报
        assertThat(run.getStatus()).isEqualTo(ImportReconRun.Status.MEASURED);
        assertThat(run.getFoundCount()).isZero();
        assertThat(run.getComparedCount()).isEqualTo(1);
    }

    // ---------- 验收 5: 跨厂 ----------

    @Test
    void anotherFactoryCannotReadOrListThisFactorysDiffsRunsOrProfiles() {
        configure(factory);
        uploads(weekly(1), capacity13(2, false), capacity14(3));
        uploadAndRun(2);
        String diffId = open().get(0).getId();

        assertThat(service.getDiff(factory, diffId).getId()).isEqualTo(diffId);
        assertThatThrownBy(() -> service.getDiff(otherFactory, diffId))
                .isInstanceOf(BusinessException.class).satisfies(e -> assertThat(codeOf(e)).isEqualTo(404));
        assertThat(service.listDiffs(otherFactory, null, null, null, null)).isEmpty();
        assertThat(service.summary(otherFactory, null, null, null).openCount()).isZero();
        assertThat(service.summary(otherFactory, null, null, null).items()).isEmpty();
        assertThat(service.recentRuns(otherFactory)).isEmpty();
        assertThat(profileService.list(otherFactory)).isEmpty();
        // 阳性对照: 本厂都读得到; 净差 26.6 kg 按单位分列
        assertThat(service.recentRuns(factory)).hasSize(1);
        assertThat(profileService.list(factory)).hasSize(2);
        ImportReconService.Summary mine = service.summary(factory, null, null, null);
        assertThat(mine.openCount()).isEqualTo(1);
        assertThat(mine.netDiffByUnit().get("kg").abs()).isEqualByComparingTo("26.6");
    }

    // ---------- M9: 过滤在库里做, 超过列表上限也数得准 ----------

    private String insertDiff(String factoryId, String key, LocalDate date, String code, String diff) {
        ImportReconDiff d = new ImportReconDiff();
        d.setFactoryId(factoryId);
        d.setDedupKey(key);
        d.setRule(ImportReconEngine.RULE_F3);
        d.setBizDate(date);
        d.setProductCode(code);
        d.setSideA("{}");
        d.setSideB("{}");
        d.setDiffValue(new BigDecimal(diff));
        d.setUnit("kg");
        d.setCauses("[]");
        d.setValueFingerprint("fp");
        d.setState(ImportReconDiff.State.OPEN);
        d.setFirstRunId("r");
        d.setLastRunId("r");
        return diffs.save(d).getId();
    }

    @Test
    void filtersAndTotalsStayRightBeyondTheListLimit() {
        LocalDate recent = LocalDate.of(2026, 11, 1);
        for (int i = 0; i < ImportReconService.LIST_MAX + 1; i++) insertDiff(factory, "K" + i, recent, "TB002", "1.5");
        LocalDate old = LocalDate.of(2026, 1, 5);
        String oldId = insertDiff(factory, "OLD", old, "TA001", "-2");

        assertThat(service.listDiffs(factory, null, null, null, null)).hasSize(ImportReconService.LIST_MAX);
        assertThat(service.listDiffs(factory, null, old, old, null)).extracting(ImportReconDiff::getId).containsExactly(oldId);
        assertThat(service.listDiffs(factory, null, null, null, " ta001 ")).extracting(ImportReconDiff::getId).containsExactly(oldId);
        ImportReconService.Summary s = service.summary(factory, null, null, null);
        assertThat(s.openCount()).isEqualTo(ImportReconService.LIST_MAX + 2);
        assertThat(s.netDiffByUnit().get("kg")).isEqualByComparingTo("749.5");
        assertThat(s.items()).hasSize(3);
        assertThat(service.summary(factory, old, old, null).openCount()).isEqualTo(1);
    }

    // ---------- 来源配置 ----------

    @Test
    void aProfileMustNameColumnsThatReallyExistOnAnUploadOfThisFactory() {
        loader.files.put(otherFactory, List.of(weekly(50)));
        uploads(weekly(1));
        assertThatThrownBy(() -> save(factory, 50, "OUTPUT_BY_LOT", WEEKLY_MAP, true, true)).as("别厂的上传")
                .satisfies(e -> assertThat(codeOf(e)).isEqualTo(404));
        assertThatThrownBy(() -> save(factory, 1, "OUTPUT_BY_LOT", WEEKLY_MAP.replace("批号", "Lotto"), true, true))
                .hasMessageContaining("Lotto").satisfies(e -> assertThat(codeOf(e)).isEqualTo(400));
        for (String role : new String[]{"PLAN", "STAGE_RECORD", "", null}) {
            assertThatThrownBy(() -> save(factory, 1, role, WEEKLY_MAP, true, true)).as("%s", role)
                    .satisfies(e -> assertThat(codeOf(e)).isEqualTo(400));
        }
        assertThatThrownBy(() -> save(factory, 1, "OUTPUT_BY_LOT", WEEKLY_MAP.replace("\"lot\":\"批号\",", ""), true, true))
                .satisfies(e -> assertThat(codeOf(e)).isEqualTo(400));
        assertThatThrownBy(() -> save(factory, 1, "OUTPUT_BY_LOT", WEEKLY_MAP, true, null))
                .satisfies(e -> assertThat(codeOf(e)).isEqualTo(400));
        assertThatThrownBy(() -> save(factory, 1, "OUTPUT_BY_LOT", WEEKLY_MAP.replace("BOX", "EUR"), true, true))
                .satisfies(e -> assertThat(codeOf(e)).isEqualTo(400));
        assertThat(profileService.list(factory)).isEmpty();

        ImportReconSourceProfile p = save(factory, 1, "OUTPUT_BY_LOT", WEEKLY_MAP, true, true);
        assertThat(p.getHeaderSignature()).isEqualTo(ImportReconEngineContractTest.signature(weekly(1)));
        // 同一种表头再存是修改, 不是第二条
        ImportReconSourceProfile again = save(factory, 1, "OUTPUT_BY_LOT", WEEKLY_MAP, true, false);
        assertThat(again.getId()).isEqualTo(p.getId());
        assertThat(profileService.list(factory)).singleElement().satisfies(x -> assertThat(x.isEnabled()).isFalse());
    }

    // ---------- 入队不拖累外层事务 ----------

    @Test
    void aFailingEnqueueInsideAnOuterTransactionNeverPoisonsIt() {
        configure(factory);
        // trigger_source 非空 ⇒ 插入必然失败。入队是 REQUIRES_NEW: 失败只在它自己的事务里, 外层照常提交
        TransactionTemplate outer = new TransactionTemplate(txManager);
        String[] result = {"未执行"};
        String outcome = outer.execute(status -> {
            result[0] = enqueuer.enqueue(factory, 1L, null);
            return "outer-committed";
        });
        assertThat(outcome).isEqualTo("outer-committed");
        assertThat(result[0]).as("入队失败返回 null, 不抛").isNull();
        assertThat(runs.findByFactoryIdOrderByStartedAtDesc(factory, PageRequest.of(0, 5))).isEmpty();
    }

    @Test
    void aSuccessfulEnqueueSurvivesEvenIfTheOuterTransactionRollsBack() {
        configure(factory);
        TransactionTemplate outer = new TransactionTemplate(txManager);
        outer.execute(status -> {
            enqueuer.enqueue(factory, 5L, ImportReconRun.Trigger.UPLOAD);
            status.setRollbackOnly();
            return null;
        });
        // 独立事务: 外层回滚不带走已入队的运行 (afterCommit 场景下外层就是已经提交的 smartbi 事务)
        assertThat(runs.countByFactoryIdAndStatus(factory, ImportReconRun.Status.PENDING)).isEqualTo(1);
    }
}
