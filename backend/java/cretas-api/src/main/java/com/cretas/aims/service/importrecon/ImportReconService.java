package com.cretas.aims.service.importrecon;

import com.cretas.aims.entity.ProductType;
import com.cretas.aims.entity.importrecon.ImportReconDiff;
import com.cretas.aims.entity.importrecon.ImportReconRun;
import com.cretas.aims.entity.importrecon.ImportReconSourceProfile;
import com.cretas.aims.exception.BusinessException;
import com.cretas.aims.repository.ProductTypeRepository;
import com.cretas.aims.repository.importrecon.ImportReconDiffRepository;
import com.cretas.aims.repository.importrecon.ImportReconRunRepository;
import com.cretas.aims.service.importrecon.ImportReconNotMeasured.Code;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.data.domain.PageRequest;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.math.BigDecimal;
import java.sql.SQLException;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/**
 * 文件导入后对账: 执行一条运行 (先看来源配置与产品库 → 按上传头去重 → 逐表流式抽取 → 引擎 → 写差异 + 运行记录) 与读接口。
 *
 * <p>执行失败一律落 FAILED (没核成), ⛔ 不抛给上传; 读接口所有按 id 的查询都带 factoryId, 别厂的 id 一律 404。
 */
@Slf4j
@Service
public class ImportReconService {

    private static final Set<String> KG_UNITS = Set.of("KG", "公斤", "千克");
    static final int LIST_MAX = 500;
    /** 超过这么久没动静的「解析中」上传视为卡死, 不再等它。 */
    static final long IN_FLIGHT_MINUTES = 30;
    private static final LocalDate DATE_MIN = LocalDate.of(1900, 1, 1);
    private static final LocalDate DATE_MAX = LocalDate.of(9999, 12, 31);

    private final ImportReconRunRepository runs;
    private final ImportReconDiffRepository diffs;
    private final ImportReconRunStore store;
    private final ProductTypeRepository products;
    private final ObjectProvider<ImportReconSourceLoader> loader;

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

    /**
     * 认领并执行一条 PENDING 运行; 任何异常落 FAILED, 不向外抛。
     *
     * @return false = 这一轮没执行 (还有同名文件在解析, 或认领前又合并进了新上传 / 已被别人认领)
     */
    public boolean execute(String runId, LocalDateTime settledBefore) {
        ImportReconRun queued = runs.findById(runId).orElse(null);
        if (queued == null || stillUploading(queued) || !store.claim(runId, settledBefore)) {
            return false;
        }
        try {
            store.finish(runId, measure(runs.findById(runId).orElseThrow()));
        } catch (Exception e) {
            // ⛔ 不记异常原文: 数据库约束异常里带 SQL 和整行业务数据
            log.error("导入对账执行失败 run={}: {}", runId, safeError(e));
            try {
                store.fail(runId);
            } catch (RuntimeException markErr) {
                log.error("导入对账 FAILED 也没写成 run={}: {}", runId, safeError(markErr));
            }
        }
        return true;
    }

    /** 同名文件还有 sheet 在解析 / 重试就先不核。查不了就不等 (执行时会落 FAILED, 不会无限等下去)。 */
    private boolean stillUploading(ImportReconRun run) {
        ImportReconSourceLoader l = loader.getIfAvailable();
        if (l == null || !store.hasEnabledProfile(run.getFactoryId())) return false;
        try {
            return l.hasInFlight(run.getFactoryId(), ImportReconRunStore.readIds(run.getUploadIds()),
                    LocalDateTime.now().minusMinutes(IN_FLIGHT_MINUTES));
        } catch (RuntimeException e) {
            log.warn("导入对账: 查正在解析的上传失败 run={}: {}", run.getId(), safeError(e));
            return false;
        }
    }

    private ImportReconEngine.Result measure(ImportReconRun run) {
        String factoryId = run.getFactoryId();
        ImportReconNotMeasured nm = new ImportReconNotMeasured();
        // 先看配置与产品库: 没有就一行上传数据都不读
        Map<String, ImportReconEngine.Profile> profiles = profiles(factoryId);
        if (profiles.isEmpty()) return nothing(nm, Code.NO_PROFILE);
        Map<String, ImportReconEngine.Product> catalog = catalog(factoryId);
        if (catalog.isEmpty()) return nothing(nm, Code.NO_CATALOG);
        ImportReconSourceLoader l = loader.getIfAvailable();
        if (l == null) {
            throw new IllegalStateException("本环境没有启用 smartbi 数据库, 读不到上传的来源表");
        }

        List<Long> ids = ImportReconRunStore.readIds(run.getUploadIds());
        boolean all = ids.isEmpty();
        List<ImportReconEngine.Head> heads = l.heads(factoryId,
                LocalDateTime.now().minusDays(ImportReconSourceLoader.LOOKBACK_DAYS), ImportReconSourceLoader.MAX_HEADS);
        Set<Long> known = new HashSet<>();
        heads.forEach(h -> known.add(h.uploadId()));
        for (Long id : ids) {
            if (!known.contains(id)) nm.add(Code.TRIGGER_MISSING, "upload#" + id);
        }
        List<ImportReconEngine.Head> latest = ImportReconEngine.latestHeads(heads);
        Set<Long> triggers = ImportReconEngine.effectiveTriggers(heads, latest, new LinkedHashSet<>(ids));
        // 触发的表排最前: 到了上限先丢旧的, 不丢这次要核的
        latest.sort(Comparator.comparing((ImportReconEngine.Head h) -> !triggers.contains(h.uploadId()))
                .thenComparing(Comparator.comparingLong(ImportReconEngine.Head::uploadId).reversed()));
        while (latest.size() > ImportReconSourceLoader.MAX_SHEETS) {
            nm.add(Code.TRUNCATED, latest.remove(latest.size() - 1).label());
        }
        if (heads.size() >= ImportReconSourceLoader.MAX_HEADS) nm.add(Code.TRUNCATED, null);

        List<ImportReconEngine.Sheet> sheets = new ArrayList<>();
        int rowsRead = 0;
        for (ImportReconEngine.Head h : latest) {
            ImportReconEngine.Profile p = profiles.get(ImportReconEngine.headerSignature(ImportReconEngine.headersOf(
                    l.sample(factoryId, h.uploadId(), ImportReconEngine.HEADER_SAMPLE_ROWS))));
            if (p == null) {
                // 不是要核的来源: 不参与; 只有它就是这次触发的上传时才说一声没核
                if (!all && triggers.contains(h.uploadId())) nm.add(Code.HEADER_UNMATCHED, h.label());
                continue;
            }
            if (!p.independent()) {
                nm.add(Code.NOT_INDEPENDENT, h.label());
                continue;
            }
            if (h.rowCount() > ImportReconSourceLoader.MAX_ROWS) {
                nm.add(Code.TOO_LARGE, h.label());
                continue;
            }
            if (rowsRead + h.rowCount() > ImportReconSourceLoader.ROW_BUDGET) {
                nm.add(Code.BUDGET, h.label());
                continue;
            }
            ImportReconEngine.SheetExtractor ex = new ImportReconEngine.SheetExtractor(h, p, catalog);
            l.readRows(factoryId, h.uploadId(), page -> {
                ex.accept(page);
                return ex.rows() <= ImportReconSourceLoader.MAX_ROWS;
            });
            rowsRead += ex.rows();
            if (ex.rows() > ImportReconSourceLoader.MAX_ROWS) {
                nm.add(Code.TOO_LARGE, h.label());
                continue;
            }
            ImportReconEngine.Sheet sheet = ex.finish(nm);
            if (sheet != null) sheets.add(sheet);
        }
        return ImportReconEngine.compare(sheets, all ? null : triggers, catalog, run.getDateFrom(), run.getDateTo(), nm);
    }

    private static ImportReconEngine.Result nothing(ImportReconNotMeasured nm, Code code) {
        nm.add(code, null);
        return new ImportReconEngine.Result(List.of(), 0, Set.of(), nm.items());
    }

    private Map<String, ImportReconEngine.Profile> profiles(String factoryId) {
        Map<String, ImportReconEngine.Profile> out = new HashMap<>();
        for (ImportReconSourceProfile p : store.enabledProfiles(factoryId)) {
            out.put(p.getHeaderSignature(), new ImportReconEngine.Profile(p.getHeaderSignature(), p.isIndependent(),
                    ImportReconColumnMap.parse(p.getColumnMap())));
        }
        return out;
    }

    /** 规范化后撞码的产品一个都不收: 说不清是哪个, 该编码的行按「不在产品库」计入没核。 */
    Map<String, ImportReconEngine.Product> catalog(String factoryId) {
        Map<String, ImportReconEngine.Product> out = new HashMap<>();
        Set<String> seen = new HashSet<>();
        for (ProductType p : products.findByFactoryId(factoryId)) {
            String code = ImportReconEngine.norm(p.getCode());
            if (code.isEmpty()) continue;
            if (!seen.add(code)) {
                out.remove(code);
                continue;
            }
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

    /** 日志里只放异常类 + SQLState, 不放 message (约束异常的 message 带 SQL 与整行数据)。 */
    static String safeError(Throwable e) {
        Throwable root = e;
        String sqlState = null;
        for (int i = 0; i < 20; i++) {
            if (root instanceof SQLException s && sqlState == null) sqlState = s.getSQLState();
            if (root.getCause() == null || root.getCause() == root) break;
            root = root.getCause();
        }
        return e.getClass().getName() + (root == e ? "" : " <- " + root.getClass().getName())
                + (sqlState == null ? "" : " sqlState=" + sqlState);
    }

    // ---------- 读 ----------

    @Transactional(readOnly = true)
    public List<ImportReconRun> recentRuns(String factoryId) {
        return runs.findByFactoryIdOrderByStartedAtDesc(factoryId, PageRequest.of(0, 30));
    }

    @Transactional(readOnly = true)
    public List<ImportReconDiff> listDiffs(String factoryId, ImportReconDiff.State state, LocalDate from, LocalDate to,
                                           String productCode) {
        return search(factoryId, state, from, to, productCode, LIST_MAX);
    }

    private List<ImportReconDiff> search(String factoryId, ImportReconDiff.State state, LocalDate from, LocalDate to,
                                         String productCode, int max) {
        return diffs.search(factoryId, state == null ? ImportReconDiff.State.OPEN : state,
                from == null ? DATE_MIN : from, to == null ? DATE_MAX : to, ImportReconEngine.norm(productCode),
                PageRequest.of(0, max));
    }

    /** 别厂的 id 一律 404, 不区分「不存在」与「不是你的」。 */
    @Transactional(readOnly = true)
    public ImportReconDiff getDiff(String factoryId, String diffId) {
        return diffs.findByIdAndFactoryId(diffId, factoryId)
                .orElseThrow(() -> new BusinessException(404, "本厂没有这条对账差异"));
    }

    @Transactional(readOnly = true)
    public Summary summary(String factoryId, LocalDate from, LocalDate to, String productCode) {
        long count = 0;
        Map<String, BigDecimal> net = new LinkedHashMap<>();
        for (Object[] r : diffs.totalsByUnit(factoryId, ImportReconDiff.State.OPEN, from == null ? DATE_MIN : from,
                to == null ? DATE_MAX : to, ImportReconEngine.norm(productCode))) {
            count += ((Number) r[1]).longValue();
            if (r[0] != null && r[2] != null) net.put((String) r[0], (BigDecimal) r[2]);
        }
        return new Summary(count, net, search(factoryId, ImportReconDiff.State.OPEN, from, to, productCode, 3));
    }

    /** 手动跑: 全厂来源互比, 可限日期窗口; 已有待执行的并成一条。 */
    public String triggerManual(String factoryId, LocalDate from, LocalDate to) {
        if (from != null && to != null && from.isAfter(to)) {
            throw new BusinessException(400, "开始日期不能晚于结束日期");
        }
        if (!store.hasEnabledProfile(factoryId)) {
            throw new BusinessException(400, "还没有配置要核对的来源");
        }
        return store.addManual(factoryId, from, to);
    }
}
