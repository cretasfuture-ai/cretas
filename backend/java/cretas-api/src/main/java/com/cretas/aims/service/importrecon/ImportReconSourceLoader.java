package com.cretas.aims.service.importrecon;

import java.time.LocalDateTime;
import java.util.Collection;
import java.util.List;
import java.util.function.Predicate;

/**
 * 读本厂已上传的来源表 (smartbi 库)。上传在 smartbi 库、差异在 cretas 库, 所以单独成接口: 实现只读, 且每个方法都按
 * {@code factoryId} 过滤。行数据只能逐页流过, ⛔ 不提供「一次读完」的方法 (prod 堆 3g, 出过把整厂上传读进内存的设计)。
 */
public interface ImportReconSourceLoader {

    /** 一次对账最多核的表数 (去重之后)。 */
    int MAX_SHEETS = 400;
    /** 单张表的行数上限。 */
    int MAX_ROWS = 20_000;
    /** 一次对账读的总行数上限。 */
    int ROW_BUDGET = 200_000;
    /** 只看最近这么多天的上传。 */
    int LOOKBACK_DAYS = 180;
    /** 上传头的读取上限 (很小的行, 不含 JSON 大列)。 */
    int MAX_HEADS = 2000;

    /** 本厂 COMPLETED 的上传头, 新的在前。 */
    List<ImportReconEngine.Head> heads(String factoryId, LocalDateTime since, int max);

    /** 这次上传的前几行 (算表头签名用); 不是本厂的上传 ⇒ 空。 */
    List<ImportReconEngine.Row> sample(String factoryId, long uploadId, int rows);

    /** 逐页读一次上传的全部行; sink 返回 false 就停。读过的页不留在持久化上下文里。 */
    void readRows(String factoryId, long uploadId, Predicate<List<ImportReconEngine.Row>> sink);

    /** 还有没有正在解析 / 重试的上传: uploadIds 空 = 本厂任何一份, 否则只看与这些上传同名的文件。 */
    boolean hasInFlight(String factoryId, Collection<Long> uploadIds, LocalDateTime updatedAfter);
}
