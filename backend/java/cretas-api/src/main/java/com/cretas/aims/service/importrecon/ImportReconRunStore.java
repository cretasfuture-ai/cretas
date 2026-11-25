package com.cretas.aims.service.importrecon;

import com.cretas.aims.entity.importrecon.ImportReconDiff;
import com.cretas.aims.entity.importrecon.ImportReconRun;
import com.cretas.aims.entity.importrecon.ImportReconSourceProfile;
import com.cretas.aims.repository.importrecon.ImportReconDiffRepository;
import com.cretas.aims.repository.importrecon.ImportReconRunRepository;
import com.cretas.aims.repository.importrecon.ImportReconSourceProfileRepository;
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
import java.util.Objects;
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
    private static final int KEY_CHUNK = 1000;

    /** S1 能核的来源角色; 别的角色即使在表里也不算「已配置」。 */
    public static final Set<ImportReconSourceProfile.Role> ROLES =
            Set.of(ImportReconSourceProfile.Role.OUTPUT_BY_LOT, ImportReconSourceProfile.Role.OUTPUT_BY_DAY);

    private final ImportReconRunRepository runs;
    private final ImportReconDiffRepository diffs;
    private final ImportReconSourceProfileRepository profiles;

    /**
     * 入队: 本厂已有 PENDING 就把 uploadId 并进去 (多 sheet 上传合并成一次跑), 没有就新建。
     * REQUIRES_NEW + 行锁; 并发新建撞部分唯一索引时抛 DataIntegrityViolationException, 由 enqueuer 重试合并。
     *
     * <p>合并一律取并集: 已有的是「全部来源」就保持全部; 上传触发没有日期窗口, 所以合并后窗口清空 (不许把新上传的日期挡在窗口外)。
     *
     * @return run id; null = 本厂没有任何已启用的来源配置, 不入队
     */
    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public String addToPending(String factoryId, ImportReconRun.Trigger trigger, Long uploadId) {
        Objects.requireNonNull(uploadId, "上传触发的对账必须带 uploadId (空集合表示全部来源)");
        if (!hasEnabledProfile(factoryId)) return null;
        List<ImportReconRun> existing = runs.lockByFactoryIdAndStatus(factoryId, ImportReconRun.Status.PENDING);
        if (!existing.isEmpty()) {
            ImportReconRun r = existing.get(0);
            Set<Long> ids = new LinkedHashSet<>(readIds(r.getUploadIds()));
            boolean all = ids.isEmpty();
            if (!all && ids.add(uploadId)) r.setUploadIds(writeJson(ids));
            r.setDateFrom(null);
            r.setDateTo(null);
            r.setUpdatedAt(LocalDateTime.now());
            return runs.save(r).getId();
        }
        ImportReconRun r = new ImportReconRun();
        r.setFactoryId(factoryId);
        r.setTriggerSource(trigger);
        r.setStatus(ImportReconRun.Status.PENDING);
        r.setUploadIds(writeJson(List.of(uploadId)));
        return runs.saveAndFlush(r).getId();
    }

    /** 手动跑: 全厂来源互比 (upload_ids 为空), 可带日期窗口。已有 PENDING 的并成一条, 窗口取并集 (任一方不限就不限)。 */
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
        r.setDateFrom(existing.isEmpty() ? from : earlier(r.getDateFrom(), from));
        r.setDateTo(existing.isEmpty() ? to : later(r.getDateTo(), to));
        r.setUpdatedAt(LocalDateTime.now());
        return runs.saveAndFlush(r).getId();
    }

    /** null = 不限, 比任何日期都宽。 */
    private static LocalDate earlier(LocalDate a, LocalDate b) {
        return a == null || b == null ? null : a.isBefore(b) ? a : b;
    }

    private static LocalDate later(LocalDate a, LocalDate b) {
        return a == null || b == null ? null : a.isAfter(b) ? a : b;
    }

    @Transactional(readOnly = true)
    public boolean hasEnabledProfile(String factoryId) {
        return profiles.existsByFactoryIdAndEnabledTrueAndRoleIn(factoryId, ROLES);
    }

    @Transactional(readOnly = true)
    public List<ImportReconSourceProfile> enabledProfiles(String factoryId) {
        return profiles.findByFactoryIdAndEnabledTrueAndRoleIn(factoryId, ROLES);
    }

    /** 认领: 只有仍是 PENDING 且已静默的才算数 (同一条不会被两个 Worker 同时执行; 认领前又合并进新上传的留到下一轮)。 */
    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public boolean claim(String runId, LocalDateTime settledBefore) {
        return runs.claim(runId, settledBefore) == 1;
    }

    /**
     * 写结果: 差异按 (factory_id, dedup_key) 更新或新建, 运行记录同事务落终态。
     * 自动关闭只有一种: 本次两侧都有记录且不差。来源没量到、一侧缺记录的一律不关; 关过又差了的重新打开。
     */
    @Transactional
    public ImportReconRun finish(String runId, ImportReconEngine.Result result) {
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
            row.setState(ImportReconDiff.State.OPEN);
            diffs.save(row);
        }
        int closed = 0;
        List<String> matched = new ArrayList<>(result.matchedKeys());
        for (int i = 0; i < matched.size(); i += KEY_CHUNK) {
            for (ImportReconDiff row : diffs.findByFactoryIdAndStateAndDedupKeyIn(run.getFactoryId(),
                    ImportReconDiff.State.OPEN, matched.subList(i, Math.min(i + KEY_CHUNK, matched.size())))) {
                row.setState(ImportReconDiff.State.AUTO_CLOSED);
                row.setLastRunId(runId);
                diffs.save(row);
                closed++;
            }
        }
        run.setAutoClosedCount(closed);
        run.setComparedCount(result.comparedCount());
        run.setFoundCount(result.diffs().size());
        run.setNotMeasured(writeJson(result.notMeasured()));
        run.setStatus(statusOf(result.comparedCount(), result.notMeasured()));
        run.setFinishedAt(LocalDateTime.now());
        return runs.save(run);
    }

    /** 量到了 = MEASURED (有没量到的来源则 PARTIAL); 一份都没比到 = NOT_MEASURED (原因在 not_measured)。 */
    static ImportReconRun.Status statusOf(int compared, List<ImportReconNotMeasured.Item> notMeasured) {
        if (compared <= 0) return ImportReconRun.Status.NOT_MEASURED;
        return notMeasured.isEmpty() ? ImportReconRun.Status.MEASURED : ImportReconRun.Status.PARTIAL;
    }

    /** 对账自己出错: 落 FAILED, 界面显示固定的「没核成」。⛔ 不落异常原文: 里面可能有 SQL / 行数据。 */
    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public void fail(String runId) {
        runs.findById(runId).ifPresent(r -> {
            r.setStatus(ImportReconRun.Status.FAILED);
            r.setNotMeasured(writeJson(List.of(ImportReconNotMeasured.Item.of(ImportReconNotMeasured.Code.FAILED))));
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
            r.setNotMeasured(writeJson(List.of(ImportReconNotMeasured.Item.of(ImportReconNotMeasured.Code.STALE))));
            r.setFinishedAt(LocalDateTime.now());
            runs.save(r);
        }
        return stale.size();
    }

    @Transactional(readOnly = true)
    public List<String> settledRunIds(LocalDateTime settledBefore, int limit) {
        return runs.findByStatusAndUpdatedAtLessThanEqualOrderByStartedAtAsc(
                        ImportReconRun.Status.PENDING, settledBefore, PageRequest.of(0, limit))
                .stream().map(ImportReconRun::getId).toList();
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
