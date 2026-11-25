package com.cretas.aims.service.importrecon;

import com.cretas.aims.entity.importrecon.ImportReconRun;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.stereotype.Component;

/**
 * 上传提交后的入队入口。⛔ 绝不让对账影响上传: 任何失败只记日志、吞掉 (运行记录缺失由每日兜底扫补)。
 * 并发入队撞「每厂一条 PENDING」部分唯一索引时, 重试一次走「并进已有 PENDING」分支。
 */
@Slf4j
@Component
@RequiredArgsConstructor
public class ImportReconEnqueuer {

    private final ImportReconRunStore store;

    /** @return 入队后的 run id; 本厂没有启用的来源配置, 或入队失败 (已记日志) 返回 null。 */
    public String enqueue(String factoryId, Long uploadId, ImportReconRun.Trigger trigger) {
        try {
            try {
                return store.addToPending(factoryId, trigger, uploadId);
            } catch (DataIntegrityViolationException race) {
                return store.addToPending(factoryId, trigger, uploadId);
            }
        } catch (RuntimeException e) {
            log.warn("导入对账入队失败 (上传不受影响) factory={} upload={} trigger={}: {}",
                    factoryId, uploadId, trigger, ImportReconService.safeError(e));
            return null;
        }
    }
}
