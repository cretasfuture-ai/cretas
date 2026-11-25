package com.cretas.aims.service.importrecon;

import com.cretas.aims.entity.ProductType;
import com.cretas.aims.entity.importrecon.ImportReconDiff;
import com.cretas.aims.entity.importrecon.ImportReconRun;
import com.cretas.aims.exception.BusinessException;
import com.cretas.aims.repository.ProductTypeRepository;
import com.cretas.aims.repository.importrecon.ImportReconDiffRepository;
import com.cretas.aims.repository.importrecon.ImportReconRunRepository;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.data.domain.PageRequest;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.math.BigDecimal;
import java.time.LocalDate;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/**
 * 文件导入后对账: 执行一条运行 (读 smartbi 来源 → 引擎 → 写差异 + 运行记录) 与读接口。
 *
 * <p>执行失败一律落 FAILED (没核成), ⛔ 不抛给上传; 读接口所有按 id 的查询都带 factoryId, 别厂的 id 一律 404。
 */
@Slf4j
@Service
public class ImportReconService {

    private static final Set<String> KG_UNITS = Set.of("KG", "公斤", "千克");
    private static final int LIST_MAX = 500;

    private final ImportReconRunRepository runs;
    private final ImportReconDiffRepository diffs;
    private final ImportReconRunStore store;
    private final ProductTypeRepository products;
    private final ObjectProvider<ImportReconSourceLoader> loader;
    private final ImportReconEngine engine = new ImportReconEngine();

    public ImportReconService(ImportReconRunRepository runs, ImportReconDiffRepository diffs, ImportReconRunStore store,
                              ProductTypeRepository products, ObjectProvider<ImportReconSourceLoader> loader) {
        this.runs = runs;
        this.diffs = diffs;
        this.store = store;
        this.products = products;
        this.loader = loader;
    }

    public record Summary(long openCount, Map<String, BigDecimal> netDiffByUnit, List<ImportReconDiff> items) {
    }

    // ---------- 执行 ----------

    /** 认领并执行一条 PENDING 运行; 任何异常落 FAILED, 不向外抛。 */
    public void execute(String runId) {
        if (!store.claim(runId)) {
            return;
        }
        try {
            ImportReconRun run = runs.findById(runId).orElseThrow();
            ImportReconSourceLoader l = loader.getIfAvailable();
            if (l == null) {
                throw new IllegalStateException("本环境没有启用 smartbi 数据库, 读不到上传的来源表");
            }
            ImportReconSourceLoader.Loaded loaded = l.load(run.getFactoryId());
            Map<String, ImportReconEngine.Product> catalog = catalog(run.getFactoryId());
            Set<Long> triggers = new java.util.LinkedHashSet<>(ImportReconRunStore.readIds(run.getUploadIds()));
            ImportReconEngine.Result result = engine.analyze(loaded.sheets(), triggers, catalog,
                    run.getDateFrom(), run.getDateTo());
            List<ImportReconEngine.NotMeasured> extra = new ArrayList<>();
            for (Map.Entry<Long, Integer> e : loaded.skippedLarge().entrySet()) {
                if (triggers.isEmpty() || triggers.contains(e.getKey())) {
                    extra.add(new ImportReconEngine.NotMeasured("upload#" + e.getKey(), "行数 " + e.getValue()
                            + " 超过 " + ImportReconSourceLoader.MAX_ROWS + ", 一期不核对超大表, 没核"));
                }
            }
            if (loaded.truncated()) {
                extra.add(new ImportReconEngine.NotMeasured("*", "本厂上传表超过 " + ImportReconSourceLoader.MAX_SHEETS
                        + " 张, 只核对了最新的"));
            }
            store.finish(runId, result, extra);
        } catch (Exception e) {
            log.error("导入对账执行失败 run={}: {}", runId, e.getMessage(), e);
            try {
                store.fail(runId, e.getClass().getSimpleName() + ": " + e.getMessage());
            } catch (RuntimeException markErr) {
                log.error("导入对账 FAILED 也没写成 run={}", runId, markErr);
            }
        }
    }

    Map<String, ImportReconEngine.Product> catalog(String factoryId) {
        Map<String, ImportReconEngine.Product> out = new HashMap<>();
        for (ProductType p : products.findByFactoryId(factoryId)) {
            if (p.getCode() == null) continue;
            String code = ImportReconEngine.norm(p.getCode());
            BigDecimal kgPerBox = null;
            BigDecimal coef = p.getBoxConversionCoefficient();
            // 箱规只在产品的基本单位就是 kg 时才当作「每箱多少 kg」; 单位不明不换算
            if (coef != null && coef.signum() > 0 && p.getUnit() != null
                    && KG_UNITS.contains(p.getUnit().trim().toUpperCase(Locale.ROOT))) {
                kgPerBox = coef;
            }
            out.put(code, new ImportReconEngine.Product(p.getId(), p.getCode(), p.getName(), kgPerBox));
        }
        return out;
    }

    // ---------- 读 ----------

    @Transactional(readOnly = true)
    public List<ImportReconRun> recentRuns(String factoryId) {
        return runs.findByFactoryIdOrderByStartedAtDesc(factoryId, PageRequest.of(0, 30));
    }

    @Transactional(readOnly = true)
    public List<ImportReconDiff> listDiffs(String factoryId, ImportReconDiff.State state, LocalDate from, LocalDate to,
                                           String productCode) {
        String code = productCode == null || productCode.isBlank() ? null : ImportReconEngine.norm(productCode);
        List<ImportReconDiff> out = new ArrayList<>();
        for (ImportReconDiff d : diffs.findByFactoryIdAndStateOrderByBizDateDescProductCodeAsc(
                factoryId, state == null ? ImportReconDiff.State.OPEN : state, PageRequest.of(0, LIST_MAX))) {
            if (from != null && (d.getBizDate() == null || d.getBizDate().isBefore(from))) continue;
            if (to != null && (d.getBizDate() == null || d.getBizDate().isAfter(to))) continue;
            if (code != null && !code.equals(ImportReconEngine.norm(d.getProductCode()))) continue;
            out.add(d);
        }
        return out;
    }

    /** 别厂的 id 一律 404, 不区分「不存在」与「不是你的」。 */
    @Transactional(readOnly = true)
    public ImportReconDiff getDiff(String factoryId, String diffId) {
        return diffs.findByIdAndFactoryId(diffId, factoryId)
                .orElseThrow(() -> new BusinessException(404, "本厂没有这条对账差异"));
    }

    @Transactional(readOnly = true)
    public Summary summary(String factoryId, LocalDate from, LocalDate to, String productCode) {
        List<ImportReconDiff> open = listDiffs(factoryId, ImportReconDiff.State.OPEN, from, to, productCode);
        Map<String, BigDecimal> net = new LinkedHashMap<>();
        for (ImportReconDiff d : open) {
            if (d.getUnit() == null || d.getDiffValue() == null) continue;
            net.merge(d.getUnit(), d.getDiffValue(), BigDecimal::add);
        }
        return new Summary(open.size(), net, open.size() > 3 ? open.subList(0, 3) : open);
    }

    /** 手动跑: 全厂来源互比, 可限日期窗口; 已有待执行的并成一条。 */
    public String triggerManual(String factoryId, LocalDate from, LocalDate to) {
        if (from != null && to != null && from.isAfter(to)) {
            throw new BusinessException(400, "开始日期不能晚于结束日期");
        }
        return store.addManual(factoryId, from, to);
    }
}
