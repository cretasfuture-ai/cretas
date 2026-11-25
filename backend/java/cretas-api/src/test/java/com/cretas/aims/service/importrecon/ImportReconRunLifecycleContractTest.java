package com.cretas.aims.service.importrecon;

import com.cretas.aims.entity.ProductType;
import com.cretas.aims.entity.importrecon.ImportReconDiff;
import com.cretas.aims.entity.importrecon.ImportReconRun;
import com.cretas.aims.exception.BusinessException;
import com.cretas.aims.repository.ProductTypeRepository;
import com.cretas.aims.repository.importrecon.ImportReconDiffRepository;
import com.cretas.aims.repository.importrecon.ImportReconRunRepository;
import com.cretas.aims.scheduler.ImportReconWorker;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.autoconfigure.domain.EntityScan;
import org.springframework.boot.test.autoconfigure.jdbc.AutoConfigureTestDatabase;
import org.springframework.boot.test.autoconfigure.orm.jpa.DataJpaTest;
import org.springframework.boot.test.context.TestConfiguration;
import org.springframework.boot.test.mock.mockito.MockBean;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Import;
import org.springframework.data.domain.PageRequest;
import org.springframework.data.jpa.repository.config.EnableJpaRepositories;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionTemplate;

import java.math.BigDecimal;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.function.Function;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.when;

/**
 * 导入对账的运行生命周期 (B468 S1): 入队 → Worker 认领执行 → 差异 / 运行记录落库, 在真实 JPA 映射上跑 (H2)。
 *
 * <p>读 smartbi 来源的 loader 换成内存桩 (上传在另一个库), 其余 (入队、认领、引擎、upsert、读接口) 全是真实代码。
 * 不开测试事务 (NOT_SUPPORTED): REQUIRES_NEW / 认领要求前一步已真正提交。每个用例用独一无二的厂号并自己清理。
 */
@DataJpaTest(showSql = false)
@AutoConfigureTestDatabase(replace = AutoConfigureTestDatabase.Replace.NONE)
@ActiveProfiles("test")
@EntityScan(basePackages = "com.cretas.aims.entity")
@EnableJpaRepositories(basePackages = "com.cretas.aims.repository.importrecon")
@Import({ImportReconService.class, ImportReconRunStore.class, ImportReconEnqueuer.class, ImportReconWorker.class,
        ImportReconRunLifecycleContractTest.Fake.class})
@Transactional(propagation = Propagation.NOT_SUPPORTED)
class ImportReconRunLifecycleContractTest {

    static class FakeLoader implements ImportReconSourceLoader {
        volatile Function<String, Loaded> fn = f -> new Loaded(List.of(), Map.of(), false);

        @Override
        public Loaded load(String factoryId) {
            return fn.apply(factoryId);
        }
    }

    @TestConfiguration
    static class Fake {
        @Bean
        FakeLoader fakeLoader() {
            return new FakeLoader();
        }
    }

    @Autowired FakeLoader loader;
    @Autowired ImportReconEnqueuer enqueuer;
    @Autowired ImportReconWorker worker;
    @Autowired ImportReconService service;
    @Autowired ImportReconRunRepository runs;
    @Autowired ImportReconDiffRepository diffs;
    @Autowired JdbcTemplate jdbc;
    @Autowired PlatformTransactionManager txManager;
    @MockBean ProductTypeRepository products;

    private final String factory = "F-RECON-" + UUID.randomUUID().toString().substring(0, 8);
    private final String otherFactory = "F-RECON-" + UUID.randomUUID().toString().substring(0, 8);

    @AfterEach
    void clean() {
        jdbc.update("DELETE FROM import_recon_diffs WHERE factory_id LIKE 'F-RECON-%'");
        jdbc.update("DELETE FROM import_recon_runs WHERE factory_id LIKE 'F-RECON-%'");
    }

    private void seedCatalog() {
        ProductType a = product("pt-a", "TA001", "测试包 A", "5.32");
        ProductType b = product("pt-b", "TB002", "测试包 B", "4.2");
        when(products.findByFactoryId(any())).thenReturn(List.of(a, b));
    }

    private static ProductType product(String id, String code, String name, String kgPerBox) {
        ProductType p = new ProductType();
        p.setId(id);
        p.setCode(code);
        p.setName(name);
        p.setUnit("kg");
        p.setBoxConversionCoefficient(new BigDecimal(kgPerBox));
        return p;
    }

    private void loaderReturns(ImportReconEngine.SourceSheet... sheets) {
        loader.fn = f -> new ImportReconSourceLoader.Loaded(List.of(sheets), Map.of(), false);
    }

    private ImportReconRun lastRun(String factoryId) {
        return runs.findByFactoryIdOrderByStartedAtDesc(factoryId, PageRequest.of(0, 1)).get(0);
    }

    // ---------- 验收 1 / 6: 两份文件 → 恰 1 条; 重传两次不重复 ----------

    @Test
    void twoUploadsGiveOneDiffAndReUploadingTwiceNeverDuplicatesIt() {
        seedCatalog();
        loaderReturns(ImportReconEngineContractTest.weekly(1), ImportReconEngineContractTest.capacity13(2, false),
                ImportReconEngineContractTest.capacity14(3));

        // 多 sheet 上传: 两个 uploadId 入队, 合并成同一条 PENDING
        String r1 = enqueuer.enqueue(factory, 1L, ImportReconRun.Trigger.UPLOAD);
        String r2 = enqueuer.enqueue(factory, 2L, ImportReconRun.Trigger.UPLOAD);
        String r3 = enqueuer.enqueue(factory, 2L, ImportReconRun.Trigger.UPLOAD);
        assertThat(r1).isNotNull().isEqualTo(r2).isEqualTo(r3);
        assertThat(runs.countByFactoryIdAndStatus(factory, ImportReconRun.Status.PENDING)).isEqualTo(1);
        assertThat(runs.findById(r1).orElseThrow().getUploadIds().replace(" ", "")).isEqualTo("[1,2]");

        assertThat(worker.drainOnce()).isGreaterThanOrEqualTo(1);

        ImportReconRun run = lastRun(factory);
        assertThat(run.getStatus()).isEqualTo(ImportReconRun.Status.MEASURED);
        assertThat(run.getComparedCount()).isEqualTo(3);
        assertThat(run.getFoundCount()).isEqualTo(1);
        assertThat(run.getFinishedAt()).isNotNull();
        List<ImportReconDiff> open = service.listDiffs(factory, ImportReconDiff.State.OPEN, null, null, null);
        assertThat(open).hasSize(1);
        ImportReconDiff d = open.get(0);
        assertThat(d.getProductCode()).isEqualTo("TA001");
        assertThat(d.getBizDate()).isEqualTo(LocalDate.of(2026, 10, 13));
        assertThat(d.getDiffValue().abs()).isEqualByComparingTo("26.6");
        assertThat(d.getUnit()).isEqualTo("kg");
        assertThat(d.getFirstRunId()).isEqualTo(run.getId());
        assertThat(d.getSideA() + d.getSideB()).contains("周生产表.xlsx", "产能分析表.xlsx", "261013-TA001");
        assertThat(d.getCauses()).contains("另试包装");

        // 周生产表被重传两次 (新 uploadId), 每次都重新入队、重新跑
        loaderReturns(ImportReconEngineContractTest.weekly(1), ImportReconEngineContractTest.capacity13(2, false),
                ImportReconEngineContractTest.capacity14(3), ImportReconEngineContractTest.weekly(11));
        enqueuer.enqueue(factory, 11L, ImportReconRun.Trigger.UPLOAD);
        worker.drainOnce();
        loaderReturns(ImportReconEngineContractTest.weekly(1), ImportReconEngineContractTest.capacity13(2, false),
                ImportReconEngineContractTest.capacity14(3), ImportReconEngineContractTest.weekly(12));
        enqueuer.enqueue(factory, 12L, ImportReconRun.Trigger.UPLOAD);
        worker.drainOnce();

        assertThat(service.listDiffs(factory, ImportReconDiff.State.OPEN, null, null, null)).hasSize(1);
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM import_recon_diffs WHERE factory_id = ?",
                Integer.class, factory)).isEqualTo(1);
        assertThat(runs.findByFactoryIdOrderByStartedAtDesc(factory, PageRequest.of(0, 10))).hasSize(3);
        ImportReconDiff after = service.listDiffs(factory, ImportReconDiff.State.OPEN, null, null, null).get(0);
        assertThat(after.getFirstRunId()).isEqualTo(run.getId());
        assertThat(after.getLastRunId()).isEqualTo(lastRun(factory).getId());
    }

    // ---------- 验收 2: 补齐 → 0 条, 且是「量到了」不是「没量到」 ----------

    @Test
    void whenTheSecondFileIsComplete_noDiffs_andTheRunIsMeasuredWithComparisons() {
        seedCatalog();
        loaderReturns(ImportReconEngineContractTest.weekly(1), ImportReconEngineContractTest.capacity13(2, true),
                ImportReconEngineContractTest.capacity14(3));
        enqueuer.enqueue(factory, 2L, ImportReconRun.Trigger.UPLOAD);
        worker.drainOnce();

        ImportReconRun run = lastRun(factory);
        assertThat(run.getStatus()).isEqualTo(ImportReconRun.Status.MEASURED);
        assertThat(run.getComparedCount()).isGreaterThan(0);
        assertThat(run.getFoundCount()).isZero();
        assertThat(service.listDiffs(factory, null, null, null, null)).isEmpty();
    }

    // ---------- 验收 3: 只传一份 → 没核, 不是没问题 ----------

    @Test
    void aSingleUploadIsNotMeasured() {
        seedCatalog();
        loaderReturns(ImportReconEngineContractTest.weekly(1));
        enqueuer.enqueue(factory, 1L, ImportReconRun.Trigger.UPLOAD);
        worker.drainOnce();

        ImportReconRun run = lastRun(factory);
        assertThat(run.getStatus()).isEqualTo(ImportReconRun.Status.NOT_MEASURED);
        assertThat(run.getComparedCount()).isZero();
        assertThat(run.getNotMeasured()).contains("没有可比的另一份来源");
        assertThat(service.listDiffs(factory, null, null, null, null)).isEmpty();
    }

    // ---------- 验收 8: 对账失败落 FAILED, 说「没核成」 ----------

    @Test
    void whenTheComparisonItselfFails_theRunIsFailedWithAReason_notSilentlyClean() {
        seedCatalog();
        loader.fn = f -> {
            throw new IllegalStateException("smartbi 库连不上");
        };
        String runId = enqueuer.enqueue(factory, 1L, ImportReconRun.Trigger.UPLOAD);
        assertThat(runId).as("入队本身成功, 上传不受影响").isNotNull();

        worker.drainOnce();

        ImportReconRun run = runs.findById(runId).orElseThrow();
        assertThat(run.getStatus()).isEqualTo(ImportReconRun.Status.FAILED);
        assertThat(run.getNotMeasured()).contains("没核成").contains("smartbi 库连不上");
        assertThat(run.getFinishedAt()).isNotNull();
        assertThat(service.listDiffs(factory, null, null, null, null)).isEmpty();
    }

    @Test
    void aRunStuckInRunningTooLongIsMarkedFailed() {
        ImportReconRun stuck = new ImportReconRun();
        stuck.setFactoryId(factory);
        stuck.setTriggerSource(ImportReconRun.Trigger.UPLOAD);
        stuck.setStatus(ImportReconRun.Status.RUNNING);
        String id = runs.saveAndFlush(stuck).getId();
        jdbc.update("UPDATE import_recon_runs SET updated_at = ? WHERE id = ?", LocalDateTime.now().minusHours(2), id);

        worker.drainOnce();

        assertThat(runs.findById(id).orElseThrow().getStatus()).isEqualTo(ImportReconRun.Status.FAILED);
    }

    // ---------- 验收 5: 跨厂读 404 ----------

    @Test
    void anotherFactoryCannotReadOrListThisFactorysDiffs() {
        seedCatalog();
        loaderReturns(ImportReconEngineContractTest.weekly(1), ImportReconEngineContractTest.capacity13(2, false),
                ImportReconEngineContractTest.capacity14(3));
        enqueuer.enqueue(factory, 2L, ImportReconRun.Trigger.UPLOAD);
        worker.drainOnce();
        String diffId = service.listDiffs(factory, null, null, null, null).get(0).getId();

        assertThat(service.getDiff(factory, diffId).getId()).isEqualTo(diffId);
        assertThatThrownBy(() -> service.getDiff(otherFactory, diffId))
                .isInstanceOf(BusinessException.class)
                .satisfies(e -> assertThat(((BusinessException) e).getCode()).isEqualTo(404));
        assertThat(service.listDiffs(otherFactory, null, null, null, null)).isEmpty();
        assertThat(service.summary(otherFactory, null, null, null).openCount()).isZero();
        assertThat(service.recentRuns(otherFactory)).isEmpty();
        // 本厂汇总: 1 条, 净差 26.6 kg 按单位分列
        ImportReconService.Summary mine = service.summary(factory, null, null, null);
        assertThat(mine.openCount()).isEqualTo(1);
        assertThat(mine.netDiffByUnit().get("kg").abs()).isEqualByComparingTo("26.6");
    }

    // ---------- 验收 7 / 8 的另一半: 入队失败不拖累外层事务 ----------

    @Test
    void aFailingEnqueueInsideAnOuterTransactionNeverPoisonsIt() {
        // 厂号超过 50 个字符 ⇒ 插入必然失败。入队是 REQUIRES_NEW: 失败只在它自己的事务里, 外层照常提交
        String tooLong = "F-RECON-" + "x".repeat(60);
        TransactionTemplate outer = new TransactionTemplate(txManager);
        String[] result = new String[1];

        String outcome = outer.execute(status -> {
            result[0] = enqueuer.enqueue(tooLong, 1L, ImportReconRun.Trigger.UPLOAD);
            return "outer-committed";
        });
        assertThat(outcome).isEqualTo("outer-committed");

        assertThat(result[0]).as("入队失败返回 null, 不抛").isNull();
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM import_recon_runs WHERE factory_id = ?",
                Integer.class, tooLong)).isZero();
    }

    @Test
    void aSuccessfulEnqueueSurvivesEvenIfTheOuterTransactionRollsBack() {
        TransactionTemplate outer = new TransactionTemplate(txManager);
        outer.execute(status -> {
            enqueuer.enqueue(factory, 5L, ImportReconRun.Trigger.UPLOAD);
            status.setRollbackOnly();
            return null;
        });
        // 独立事务: 外层回滚不带走已入队的运行 (afterCommit 场景下外层就是已经提交的 smartbi 事务)
        assertThat(runs.countByFactoryIdAndStatus(factory, ImportReconRun.Status.PENDING)).isEqualTo(1);
    }

    @Test
    void manualRunCoversAllSourcesWithinTheDateWindowAndMergesIntoThePendingRun() {
        seedCatalog();
        loaderReturns(ImportReconEngineContractTest.weekly(1), ImportReconEngineContractTest.capacity13(2, false),
                ImportReconEngineContractTest.capacity14(3));
        String first = service.triggerManual(factory, LocalDate.of(2026, 10, 14), LocalDate.of(2026, 10, 14));
        String second = service.triggerManual(factory, LocalDate.of(2026, 10, 14), LocalDate.of(2026, 10, 14));
        assertThat(second).isEqualTo(first);
        assertThatThrownBy(() -> service.triggerManual(factory, LocalDate.of(2026, 10, 15), LocalDate.of(2026, 10, 1)))
                .isInstanceOf(BusinessException.class);

        worker.drainOnce();

        ImportReconRun run = runs.findById(first).orElseThrow();
        assertThat(run.getTriggerSource()).isEqualTo(ImportReconRun.Trigger.MANUAL);
        // 窗口只含 10-14: 10-13 那条 26.6kg 不在窗口里, 不报
        assertThat(run.getStatus()).isEqualTo(ImportReconRun.Status.MEASURED);
        assertThat(run.getFoundCount()).isZero();
        assertThat(run.getComparedCount()).isEqualTo(1);
    }
}
