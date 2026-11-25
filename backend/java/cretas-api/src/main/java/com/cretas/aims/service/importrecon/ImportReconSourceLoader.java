package com.cretas.aims.service.importrecon;

import java.util.List;
import java.util.Map;

/**
 * 读本厂已上传的来源表 (smartbi 库)。上传在 smartbi 库、差异在 cretas 库, 所以单独成接口:
 * 实现只读, 且只返回 {@code factoryId} 自己的上传。
 */
public interface ImportReconSourceLoader {

    /**
     * @param sheets       本厂 COMPLETED 状态的上传 (按 uploadId 新到旧, 最多 {@link #MAX_SHEETS} 张)
     * @param skippedLarge 行数超过 {@link #MAX_ROWS} 而没读的 uploadId → 行数 (一期不核对超大表)
     * @param truncated    本厂可用上传超过 MAX_SHEETS, 只读了最新的
     */
    record Loaded(List<ImportReconEngine.SourceSheet> sheets, Map<Long, Integer> skippedLarge, boolean truncated) {
    }

    int MAX_SHEETS = 400;
    int MAX_ROWS = 20_000;

    Loaded load(String factoryId);
}
