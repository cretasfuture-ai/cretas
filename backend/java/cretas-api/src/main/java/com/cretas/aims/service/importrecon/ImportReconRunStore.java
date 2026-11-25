package com.cretas.aims.service.importrecon;

import com.cretas.aims.entity.importrecon.ImportReconDiff;
import com.cretas.aims.entity.importrecon.ImportReconRun;
import com.cretas.aims.repository.importrecon.ImportReconDiffRepository;
import com.cretas.aims.repository.importrecon.ImportReconRunRepository;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import lombok.RequiredArgsConstructor;
import org.springframework.data.domain.PageRequest;
import org.springframework.stereotype.Component;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDate;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Optional;
import java.util.Set;

/**
 * 运行记录 / 差异的事务写入口 (cretas 库, 默认事务管理器)。单独成 bean 是为了让 REQUIRES_NEW 走代理:
 * 上传在 smartbi 库提交之后才调到这里, 失败只能影响本条运行, 不能回滚或拖垮上传。
 */
@Component
@RequiredArgsConstructor
public class ImportReconRunStore {

    private static final ObjectMapper JSON = new ObjectMapper();
    private static final int NOT_MEASURED_MAX = 200;

    private final ImportReconRunRepository runs;
    private final ImportReconDiffRepository diffs;

    /**
     * 入队: 本厂已有 PENDING 就把 uploadId 并进去 (多 sheet 上传合并成一次跑), 没有就新建。
     * REQUIRES_NEW + 行锁; 并发新建撞部分唯一索引时抛 DataIntegrityViolationException, 由 enqueuer 重试合并。
     */
    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public String addToPending(String factoryId, ImportReconRun.Trigger trigger, Long uploadId) {
        List<ImportReconRun> existing = runs.lockByFactoryIdAndStatus(factoryId, ImportReconRun.Status.PENDING);
        if (!existing.isEmpty()) {
            ImportReconRun r = existing.get(0);
            if (uploadId != null) {
                Set<Long> ids = new LinkedHashSet<>(readIds(r.getUploadIds()));
                if (ids.add(uploadId)) r.setUploadIds(writeJson(ids));
            }
            return runs.save(r).getId();
        }
        ImportReconRun r = new ImportReconRun();
        r.setFactoryId(factoryId);
        r.setTriggerSource(trigger);
        r.setStatus(ImportReconRun.Status.PENDING);
        r.setUploadIds(uploadId == null ? "[]" : writeJson(List.of(uploadId)));
        return runs.saveAndFlush(r).getId();
    }

    /** 手动跑: 带日期窗口, 全厂来源互比 (upload_ids 为空)。已有 PENDING 的并成一条并带上窗口。 */
    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public String addManual(String factoryId, LocalDate from, LocalDate to) {
        List<ImportReconRun> existing = runs.lockByFactoryIdAndStatus(factoryId, ImportReconRun.Status.PENDING);
        ImportReconRun r = existing.isEmpty() ? new ImportReconRun() : existing.get(0);
        if (existing.isEmpty()) {
            r.setFactoryId(factoryId);
            r.setStatus(ImportReconRun.Status.PENDING);
        }
        r.setTriggerSource(ImportReconRun.Trigger.MANUAL);
        r.setUploadIds("[]");
        r.setDateFrom(from);
        r.setDateTo(to);
        return runs.saveAndFlush(r).getId();
    }

    /** 认领: 只有仍是 PENDING 的才算数 (同一条不会被两个 Worker 同时执行)。 */
    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public boolean claim(String runId) {
        return runs.claim(runId, LocalDateTime.now()) == 1;
    }

    /** 写结果: 差异按 (factory_id, dedup_key) 更新或新建, 运行记录同事务落终态。 */
    @Transactional
    public ImportReconRun finish(String runId, ImportReconEngine.Result result,
                                 List<ImportReconEngine.NotMeasured> extraNotMeasured) {
        ImportReconRun run = runs.findById(runId).orElseThrow();
        for (ImportReconEngine.DiffDraft d : result.diffs()) {
            Optional<ImportReconDiff> hit = diffs.findByFactoryIdAndDedupKey(run.getFactoryId(), d.dedupKey());
            ImportReconDiff row = hit.orElseGet(() -> {
                ImportReconDiff n = new ImportReconDiff();
                n.setFactoryId(run.getFactoryId());
                n.setDedupKey(d.dedupKey());
                n.setRule(d.rule());
                n.setFirstRunId(runId);
                return n;
            });
            row.setBizDate(d.bizDate());
            row.setProductCode(d.productCode());
            row.setProductTypeId(d.productTypeId());
            row.setLotNo(d.lotNo());
            row.setSideA(d.sideAJson());
            row.setSideB(d.sideBJson());
            row.setDiffValue(d.diffValue());
            row.setUnit(d.unit());
            row.setCauses(d.causesJson());
            row.setValueFingerprint(d.fingerprint());
            row.setLastRunId(runId);
            diffs.save(row);
        }
        List<ImportReconEngine.NotMeasured> nm = new ArrayList<>(result.notMeasured());
        nm.addAll(extraNotMeasured);
        if (nm.size() > NOT_MEASURED_MAX) nm = new ArrayList<>(nm.subList(0, NOT_MEASURED_MAX));
        run.setComparedCount(result.comparedCount());
        run.setFoundCount(result.diffs().size());
        run.setNotMeasured(writeJson(nm));
        run.setStatus(statusOf(result.comparedCount(), nm));
        run.setFinishedAt(LocalDateTime.now());
        return runs.save(run);
    }

    /** 量到了 = MEASURED (有没量到的来源则 PARTIAL); 一份都没比到 = NOT_MEASURED (原因在 not_measured)。 */
    static ImportReconRun.Status statusOf(int compared, List<ImportReconEngine.NotMeasured> notMeasured) {
        if (compared <= 0) return ImportReconRun.Status.NOT_MEASURED;
        return notMeasured.isEmpty() ? ImportReconRun.Status.MEASURED : ImportReconRun.Status.PARTIAL;
    }

    /** 对账自己出错: 落 FAILED 并写原因, 界面显示「没核成」而不是「没有问题」。 */
    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public void fail(String runId, String reason) {
        runs.findById(runId).ifPresent(r -> {
            r.setStatus(ImportReconRun.Status.FAILED);
            r.setNotMeasured(writeJson(List.of(new ImportReconEngine.NotMeasured("*", "对账出错没核成: " + abbreviate(reason)))));
            r.setFinishedAt(LocalDateTime.now());
            runs.save(r);
        });
    }

    /** Worker 进程中途退出会留下一直 RUNNING 的运行, 超时的一律标 FAILED。 */
    @Transactional
    public int failStale(LocalDateTime before) {
        List<ImportReconRun> stale = runs.findByStatusAndUpdatedAtBefore(ImportReconRun.Status.RUNNING, before);
        for (ImportReconRun r : stale) {
            r.setStatus(ImportReconRun.Status.FAILED);
            r.setNotMeasured(writeJson(List.of(new ImportReconEngine.NotMeasured("*", "对账执行超时, 没核成"))));
            r.setFinishedAt(LocalDateTime.now());
            runs.save(r);
        }
        return stale.size();
    }

    @Transactional(readOnly = true)
    public List<String> pendingRunIds(int limit) {
        return runs.findByStatusOrderByStartedAtAsc(ImportReconRun.Status.PENDING, PageRequest.of(0, limit))
                .stream().map(ImportReconRun::getId).toList();
    }

    static String abbreviate(String s) {
        if (s == null) return "未知原因";
        return s.length() > 300 ? s.substring(0, 300) : s;
    }

    static List<Long> readIds(String json) {
        try {
            return JSON.readValue(json == null ? "[]" : json, new TypeReference<List<Long>>() {
            });
        } catch (Exception e) {
            throw new IllegalStateException("upload_ids 不是合法 JSON 数组: " + json, e);
        }
    }

    static String writeJson(Object o) {
        try {
            return JSON.writeValueAsString(o);
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }
}
