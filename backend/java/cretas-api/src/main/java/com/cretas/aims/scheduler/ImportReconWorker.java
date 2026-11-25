package com.cretas.aims.scheduler;

import com.cretas.aims.service.importrecon.ImportReconRunStore;
import com.cretas.aims.service.importrecon.ImportReconService;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import net.javacrumbs.shedlock.spring.annotation.SchedulerLock;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

import java.time.LocalDateTime;
import java.util.List;

/**
 * 导入对账 Worker: 每 30 秒取待执行的运行逐条执行 (多实例靠 ShedLock + 认领只让一个执行)。
 * 上传提交后只入队, 真正的对账在这里跑, 所以对账慢 / 失败都不影响上传。
 */
@Slf4j
@Component
@RequiredArgsConstructor
public class ImportReconWorker {

    static final int BATCH = 20;
    static final long STALE_MINUTES = 30;
    /** 入队后静默这么久才认领: 一份文件的多张 sheet 各自提交, 没传完就核会误报。 */
    static final long SETTLE_SECONDS = 60;

    private final ImportReconRunStore store;
    private final ImportReconService service;

    @Scheduled(fixedDelayString = "${cretas.import-recon.poll-ms:30000}", initialDelayString = "${cretas.import-recon.initial-delay-ms:60000}")
    @SchedulerLock(name = "ImportReconWorker.drain", lockAtMostFor = "PT10M", lockAtLeastFor = "PT5S")
    public void drain() {
        drainOnce();
    }

    /** 拆出来方便不带调度器直接调 (测试 / 手动)。返回本轮执行的条数。 */
    public int drainOnce() {
        return drainOnce(LocalDateTime.now());
    }

    public int drainOnce(LocalDateTime now) {
        int stale = store.failStale(now.minusMinutes(STALE_MINUTES));
        if (stale > 0) {
            log.warn("导入对账: {} 条运行卡在 RUNNING 超过 {} 分钟, 已标 FAILED", stale, STALE_MINUTES);
        }
        LocalDateTime settledBefore = now.minusSeconds(SETTLE_SECONDS);
        int executed = 0;
        for (String id : store.settledRunIds(settledBefore, BATCH)) {
            if (service.execute(id, settledBefore)) executed++;
        }
        return executed;
    }
}
