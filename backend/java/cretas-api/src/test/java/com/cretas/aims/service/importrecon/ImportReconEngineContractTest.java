package com.cretas.aims.service.importrecon;

import com.cretas.aims.service.importrecon.ImportReconEngine.DiffDraft;
import com.cretas.aims.service.importrecon.ImportReconEngine.Head;
import com.cretas.aims.service.importrecon.ImportReconEngine.Product;
import com.cretas.aims.service.importrecon.ImportReconEngine.Profile;
import com.cretas.aims.service.importrecon.ImportReconEngine.Result;
import com.cretas.aims.service.importrecon.ImportReconEngine.Row;
import com.cretas.aims.service.importrecon.ImportReconEngine.Sheet;
import com.cretas.aims.service.importrecon.ImportReconEngine.SheetExtractor;
import com.cretas.aims.service.importrecon.ImportReconNotMeasured.Code;
import com.cretas.aims.service.importrecon.ImportReconNotMeasured.Item;
import org.junit.jupiter.api.Test;

import java.math.BigDecimal;
import java.time.LocalDate;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.stream.Collectors;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * 文件×文件产量对账引擎 (B468 S1 F3)。样本是自造的脱敏小样: 产品「测试包 A / B」, 编码 TA001 / TB002 自造,
 * 形状照味美那两份表: 周生产表 (Data 为 Excel 序列号且只在每日首行 + 批号 + 箱数) 与
 * 产能分析表 (每天一个 sheet, 日期只在 sheet 名里; 产品编号 / 早 / 晚 / 合计 / 折合公斤数, 外加一行备注原文)。
 *
 * <p>26.6 = 5 箱 × 5.32 kg/箱 (测试包 A)。P 编号 = 终审探针的同一份输入。
 */
class ImportReconEngineContractTest {

    static final String WEEKLY = "周生产表.xlsx";
    static final String CAPACITY = "产能分析表.xlsx";
    static final String WEEKLY_MAP = "{\"dateFrom\":\"COLUMN\",\"date\":\"Data\",\"code\":\"编码\",\"lot\":\"批号\","
            + "\"qty\":[{\"column\":\"箱数\",\"unit\":\"BOX\"}]}";
    static final String CAPACITY_MAP = "{\"dateFrom\":\"SHEET_NAME\",\"code\":\"产品编号\","
            + "\"qty\":[{\"column\":\"折合公斤数\",\"unit\":\"KG\"}]}";
    private static final String DAY_BOX = "{\"dateFrom\":\"COLUMN\",\"date\":\"日期\",\"code\":\"编码\","
            + "\"qty\":[{\"column\":\"箱数\",\"unit\":\"BOX\"}]}";
    private static final String SHEET_BOX = "{\"dateFrom\":\"SHEET_NAME\",\"code\":\"编码\","
            + "\"qty\":[{\"column\":\"箱数\",\"unit\":\"BOX\"}]}";
    private static final String SIG_A = "a".repeat(64);
    private static final String SIG_B = "b".repeat(64);
    private static final LocalDate D13 = LocalDate.of(2026, 10, 13);
    private static final LocalDate D14 = LocalDate.of(2026, 10, 14);
    private static final String NOTE = "PS：另试包装：生产5箱 测试包A L:261013 5箱。";

    /** 一张还没抽取的来源表 (Lifecycle 用例也用它喂假 loader)。 */
    record Raw(Head head, List<Row> rows) {
        static Raw of(long id, String file, String sheet, List<Row> rows) {
            return new Raw(new Head(id, file, sheet, rows.size(), null), rows);
        }
    }

    static Map<String, Product> catalog() {
        return catalog(new BigDecimal("5.32"));
    }

    static Map<String, Product> catalog(BigDecimal kgPerBoxA) {
        Map<String, Product> m = new HashMap<>();
        m.put("TA001", new Product("pt-a", "TA001", "测试包 A", kgPerBoxA));
        m.put("TB002", new Product("pt-b", "TB002", "测试包 B", new BigDecimal("4.2")));
        m.put("24010", new Product("pt-c", "24010", "测试包 C", new BigDecimal("5.4")));
        return m;
    }

    private static long serial(LocalDate d) {
        return ChronoUnit.DAYS.between(LocalDate.of(1899, 12, 30), d);
    }

    static Map<String, Object> row(Object... kv) {
        Map<String, Object> m = new LinkedHashMap<>();
        for (int i = 0; i < kv.length; i += 2) m.put((String) kv[i], kv[i + 1]);
        return m;
    }

    @SafeVarargs
    static List<Row> rows(Map<String, Object>... rs) {
        List<Row> out = new ArrayList<>();
        for (Map<String, Object> r : rs) out.add(new Row(out.size(), r));
        return out;
    }

    private static Map<String, Object> w(Object date, String code, Object boxes) {
        return row("日期", date, "编码", code, "箱数", boxes);
    }

    private static Map<String, Object> c(String code, Object boxes) {
        return row("编码", code, "箱数", boxes);
    }

    /** 周生产表: 日期是序列号, 只在每日首行, 其余行留空 (需向下填充)。10-13 有 TB002 10 箱 + TA001 5 箱。 */
    static Raw weekly(long uploadId) {
        return Raw.of(uploadId, WEEKLY, "SETTIMANA 12-10_17-10", rows(
                row("Data", serial(D13), "编码", "TB002", "批号", "261013-TB002", "箱数", 10),
                row("Data", null, "编码", "TA001", "批号", "261013-TA001", "箱数", 5),
                row("Data", serial(D14), "编码", "TB002", "批号", "261014", "箱数", 8)));
    }

    /** 产能分析表 10-13 那一页: 没有 TA001, 末尾有一行备注原文。日期只在 sheet 名里。 */
    static Raw capacity13(long uploadId, boolean withTa001) {
        List<Map<String, Object>> rs = new ArrayList<>();
        rs.add(row("产品编号", "TB002", "早", 6, "晚", 4, "合计", 10, "折合公斤数", 42.0));
        if (withTa001) rs.add(row("产品编号", "TA001", "早", 3, "晚", 2, "合计", 5, "折合公斤数", 26.6));
        rs.add(row("产品编号", NOTE));
        List<Row> out = new ArrayList<>();
        for (Map<String, Object> r : rs) out.add(new Row(out.size(), r));
        return Raw.of(uploadId, CAPACITY, "2026年10月13日", out);
    }

    static Raw capacity14(long uploadId) {
        return Raw.of(uploadId, CAPACITY, "2026年10月14日", rows(
                row("产品编号", "TB002", "早", 5, "晚", 3, "合计", 8, "折合公斤数", 33.6)));
    }

    static String signature(Raw raw) {
        return ImportReconEngine.headerSignature(ImportReconEngine.headersOf(raw.rows()));
    }

    // ---------- 跑引擎 ----------

    private static final class Bench {
        final ImportReconNotMeasured nm = new ImportReconNotMeasured();
        final List<Sheet> sheets = new ArrayList<>();
        Map<String, Product> catalog = catalog();

        Bench add(String sig, String map, Raw raw) {
            SheetExtractor ex = new SheetExtractor(raw.head(),
                    new Profile(sig, true, ImportReconColumnMap.parse(map)), catalog);
            // 一行一页: 向下填充、命中率、哈希都必须跨页成立
            for (Row r : raw.rows()) ex.accept(List.of(r));
            Sheet s = ex.finish(nm);
            if (s != null) sheets.add(s);
            return this;
        }

        Bench a(String map, long id, String file, String sheet, List<Row> rows) {
            return add(SIG_A, map, Raw.of(id, file, sheet, rows));
        }

        Bench b(String map, long id, String file, String sheet, List<Row> rows) {
            return add(SIG_B, map, Raw.of(id, file, sheet, rows));
        }

        Result all() {
            return ImportReconEngine.compare(sheets, null, catalog, null, null, nm);
        }

        Result triggeredBy(Long... ids) {
            return ImportReconEngine.compare(sheets, Set.of(ids), catalog, null, null, nm);
        }
    }

    private static Bench files(Map<String, Product> catalog, Raw... raws) {
        Bench b = new Bench();
        b.catalog = catalog;
        for (Raw r : raws) {
            b.add(signature(r), WEEKLY.equals(r.head().fileName()) ? WEEKLY_MAP : CAPACITY_MAP, r);
        }
        return b;
    }

    private static Result run(Raw... raws) {
        return files(catalog(), raws).all();
    }

    private static Map<Code, Integer> counts(Result r) {
        return r.notMeasured().stream().collect(Collectors.toMap(Item::code, Item::count));
    }

    // ---------- 验收 1: 两份文件 → 恰 1 条, 差 26.6kg, 两侧出处齐 ----------

    @Test
    void twoFilesYieldExactlyOneDiffOf26Point6KgWithBothSides() {
        Result r = run(weekly(1), capacity13(2, false), capacity14(3));

        assertThat(r.diffs()).hasSize(1);
        DiffDraft d = r.diffs().get(0);
        assertThat(d.bizDate()).isEqualTo(D13);
        assertThat(d.productCode()).isEqualTo("TA001");
        assertThat(d.productTypeId()).isEqualTo("pt-a");
        assertThat(d.unit()).isEqualTo("kg");
        assertThat(d.diffValue().abs()).isEqualByComparingTo("26.6");
        assertThat(d.lotNo()).isEqualTo("261013-TA001");
        assertThat(d.sideAJson() + d.sideBJson()).contains(WEEKLY, CAPACITY, "SETTIMANA 12-10_17-10", "批号=261013-TA001");
        // 缺记录写「没有这一条」(present=false, value=null), 不写 0
        String capacitySide = d.sideAJson().contains("\"fileName\":\"" + CAPACITY + "\"") ? d.sideAJson() : d.sideBJson();
        assertThat(capacitySide).contains("\"present\":false").contains("\"value\":null");
        // 比到了: 10-13 两个产品 + 10-14 一个产品; 备注那一行没有数量, 不是数据行, 不算没核
        assertThat(r.comparedCount()).isEqualTo(3);
        assertThat(r.notMeasured()).isEmpty();
    }

    @Test
    void theSameInputsGiveTheSameDedupKeyAndFingerprintSoReRunsDoNotDuplicate() {
        DiffDraft first = run(weekly(1), capacity13(2, false), capacity14(3)).diffs().get(0);
        DiffDraft again = run(weekly(12), capacity13(13, false), capacity14(14)).diffs().get(0);
        assertThat(again.dedupKey()).isEqualTo(first.dedupKey()).hasSizeLessThanOrEqualTo(255);
        assertThat(again.fingerprint()).isEqualTo(first.fingerprint());
    }

    // ---------- 验收 2: 补齐后 0 条, 且确实比过 ----------

    @Test
    void whenTheMissingRowIsAddedThereAreZeroDiffsButTheComparisonDidRun() {
        Result r = run(weekly(1), capacity13(2, true), capacity14(3));
        assertThat(r.diffs()).isEmpty();
        assertThat(r.comparedCount()).isEqualTo(3);
        assertThat(r.notMeasured()).isEmpty();
        assertThat(r.matchedKeys()).as("两侧都量到且不差").hasSize(3);
    }

    // ---------- 验收 3: 只传一份 → 没核 ----------

    @Test
    void aSingleFileIsNotMeasuredAndReportsNothing() {
        Result r = run(weekly(1));
        assertThat(r.diffs()).isEmpty();
        assertThat(r.comparedCount()).isZero();
        assertThat(counts(r)).containsOnlyKeys(Code.NO_COUNTERPART);
        assertThat(files(catalog(), weekly(1)).triggeredBy(1L).notMeasured()).extracting(Item::code)
                .containsExactly(Code.NO_COUNTERPART);
    }

    // ---------- 验收 4: 配置的编码列与产品库命中 <80% ⇒ 没核 (80% 恰好可以) ----------

    private static Raw capacityWithCodeHit(int hits, int total) {
        List<Row> rows = new ArrayList<>();
        for (int i = 0; i < total; i++) {
            rows.add(new Row(i, row("产品编号", i < hits ? "TB002" : "ZZ9" + i, "合计", 10, "折合公斤数", 42.0)));
        }
        return Raw.of(2, CAPACITY, "2026年10月13日", rows);
    }

    @Test
    void aConfiguredCodeColumnThatHitsUnderEightyPercentIsNotMeasured() {
        Result r = run(weekly(1), capacityWithCodeHit(3, 4));   // 75%
        assertThat(r.diffs()).isEmpty();
        assertThat(r.comparedCount()).isZero();
        assertThat(counts(r)).containsEntry(Code.CODE_HIT_LOW, 1);
    }

    @Test
    void aConfiguredCodeColumnThatHitsExactlyEightyPercentIsUsedAndTheUnknownRowIsCounted() {
        Result r = run(weekly(1), capacityWithCodeHit(4, 5));   // 80%
        assertThat(r.comparedCount()).isGreaterThan(0);
        assertThat(counts(r)).doesNotContainKey(Code.CODE_HIT_LOW).containsEntry(Code.ROW_UNKNOWN_CODE, 1);
    }

    // ---------- H1 / H2: 只读配置点名的列 ----------

    @Test
    void p1P16_moneyAndNoteColumnsThatTheProfileDoesNotNameNeverReachTheOutput() {
        Result r = new Bench()
                .a(DAY_BOX, 1, "a.xlsx", "x", rows(
                        row("日期", "2026-10-13", "编码", "TB002", "箱数", 10, "Prezzo €/kg", 3.517, "备注", "客户单价 28.53元/箱")))
                .b(SHEET_BOX, 2, "b.xlsx", "2026年10月13日", rows(
                        row("编码", "TB002", "箱数", 9, "Prezzo €/kg", 3.517),
                        row("编码", null, "箱数", null, "备注", "TB002 客户单价 28.53元/箱")))
                .all();
        assertThat(r.diffs()).hasSize(1);
        DiffDraft d = r.diffs().get(0);
        assertThat(d.unit()).isEqualTo("箱");
        assertThat(d.diffValue().abs()).isEqualByComparingTo("1");
        assertThat(d.toString() + r.notMeasured()).doesNotContain("3.517", "28.53", "Prezzo", "单价");
        assertThat(d.causesJson()).isEqualTo("[]");
    }

    @Test
    void p3_aSheetNameDateProfileIgnoresOtherDateLikeColumns() {
        Result r = new Bench()
                .a(DAY_BOX, 1, "a.xlsx", "x", rows(w("2026-10-13", "TB002", 10)))
                .b(SHEET_BOX, 2, "b.xlsx", "2026年10月13日", rows(
                        row("编码", "TB002", "到期日", "2027-10-13", "箱数", 10)))
                .all();
        assertThat(r.comparedCount()).isEqualTo(1);
        assertThat(r.diffs()).isEmpty();
        assertThat(r.notMeasured()).isEmpty();
    }

    @Test
    void p7_theConfiguredQuantityIsUsedNotAnotherColumnWhoseNameLooksLikeKg() {
        Result r = new Bench()
                .a(DAY_BOX, 1, "a.xlsx", "x", rows(
                        row("日期", "2026-10-13", "编码", "TB002", "箱数", 10, "废品kg", 1.5)))
                .b("{\"dateFrom\":\"SHEET_NAME\",\"code\":\"编码\",\"qty\":[{\"column\":\"产量kg\",\"unit\":\"KG\"}]}",
                        2, "b.xlsx", "2026年10月13日", rows(row("编码", "TB002", "产量kg", 42)))
                .all();
        assertThat(r.comparedCount()).isEqualTo(1);
        assertThat(r.diffs()).isEmpty();
    }

    // ---------- 批号不截断 (H3) ----------

    @Test
    void p11_manyLotsAreKeptWhole() {
        List<Row> ls = new ArrayList<>();
        for (int i = 0; i < 16; i++) {
            ls.add(new Row(i, row("日期", "2026-10-13", "编码", "TB002", "批号", "261013-TB002-" + (10 + i), "箱数", 1)));
        }
        Result r = new Bench()
                .a("{\"dateFrom\":\"COLUMN\",\"date\":\"日期\",\"code\":\"编码\",\"lot\":\"批号\","
                        + "\"qty\":[{\"column\":\"箱数\",\"unit\":\"BOX\"}]}", 1, "a.xlsx", "x", ls)
                .b(SHEET_BOX, 2, "b.xlsx", "2026年10月13日", rows(c("TB002", 10)))
                .all();
        assertThat(r.diffs()).hasSize(1);
        assertThat(r.diffs().get(0).diffValue().abs()).isEqualByComparingTo("6");
        assertThat(r.diffs().get(0).lotNo().split(",")).hasSize(16).contains("261013-TB002-10", "261013-TB002-25");
    }

    // ---------- 日期 (M3 / M4a) ----------

    private static List<Row> weekWithOneForeignDate() {
        List<Map<String, Object>> wk = new ArrayList<>(Arrays.asList(
                w("2026-10-13", "TA001", 5), w(null, "TB002", 5), w(null, "TB002", 1),
                w("14/10/2026", "24010", 0), w(null, "TA001", 8), w(null, "TB002", 9)));
        for (int i = 0; i < 20; i++) wk.add(w(i == 0 ? "2026-10-15" : null, "TA001", 1));
        List<Row> out = new ArrayList<>();
        for (Map<String, Object> r : wk) out.add(new Row(out.size(), r));
        return out;
    }

    private static final List<Row> CAP_13 = rows(c("TA001", 5), c("TB002", 6));

    @Test
    void p4_anUnreadableDateStopsTheFillDownAndItsRowsAreCountedNotMovedToTheDayAbove() {
        Result r = new Bench().a(DAY_BOX, 1, "week.xlsx", "x", weekWithOneForeignDate())
                .b(SHEET_BOX, 2, "cap.xlsx", "2026年10月13日", CAP_13).all();
        assertThat(r.diffs()).as("10-14 的产量不许记到 10-13 头上").isEmpty();
        assertThat(r.comparedCount()).isEqualTo(2);
        assertThat(counts(r)).containsEntry(Code.ROW_BAD_DATE, 3).containsEntry(Code.ONE_SIDED_DATE, 1);
    }

    @Test
    void p4_withDayMonthYearConfiguredTheSameFileReadsCompletely() {
        String dmy = DAY_BOX.replace("\"code\"", "\"dateFormat\":\"DMY\",\"code\"");
        Result r = new Bench().a(dmy, 1, "week.xlsx", "x", weekWithOneForeignDate())
                .b(SHEET_BOX, 2, "cap.xlsx", "2026年10月13日", CAP_13)
                .b(SHEET_BOX, 3, "cap.xlsx", "2026年10月14日", rows(c("24010", 0), c("TA001", 8), c("TB002", 9))).all();
        assertThat(r.diffs()).isEmpty();
        assertThat(r.comparedCount()).isEqualTo(5);
        assertThat(counts(r)).doesNotContainKey(Code.ROW_BAD_DATE);
    }

    @Test
    void p5_aDateRangeSheetNameIsNoDateAtAll() {
        Result r = new Bench().a(SHEET_BOX, 1, "a.xlsx", "2026.10.12-10.17", rows(c("TB002", 60)))
                .b(SHEET_BOX, 2, "b.xlsx", "2026年10月12日", rows(c("TB002", 10))).all();
        assertThat(r.diffs()).isEmpty();
        assertThat(r.comparedCount()).isZero();
        assertThat(counts(r)).containsEntry(Code.SHEET_NO_DATE, 1);
    }

    @Test
    void datesParseOnlyWhenTheWholeCellIsOneDate() {
        var ymd = ImportReconColumnMap.DateFormat.YMD;
        var dmy = ImportReconColumnMap.DateFormat.DMY;
        assertThat(ImportReconEngine.parseDate(serial(D13), ymd)).isEqualTo(D13);
        assertThat(ImportReconEngine.parseDate((double) serial(D13), ymd)).isEqualTo(D13);
        assertThat(ImportReconEngine.parseDate("2026-10-13", ymd)).isEqualTo(D13);
        assertThat(ImportReconEngine.parseDate("2026/10/13 00:00:00", ymd)).isEqualTo(D13);
        assertThat(ImportReconEngine.parseDate("2026年10月13日", ymd)).isEqualTo(D13);
        assertThat(ImportReconEngine.parseDate("13/10/2026", dmy)).isEqualTo(D13);
        assertThat(ImportReconEngine.parseDate("13/10/2026", ymd)).isNull();
        assertThat(ImportReconEngine.parseDate(5, ymd)).isNull();
        assertThat(ImportReconEngine.parseDate(261013, ymd)).isNull();
        assertThat(ImportReconEngine.parseDate("2026.10.12-10.17", ymd)).isNull();
        assertThat(ImportReconEngine.parseDate("2026-13-40", ymd)).isNull();
        assertThat(ImportReconEngine.parseSheetDate("早班 2026年10月13日", ymd)).isEqualTo(D13);
        assertThat(ImportReconEngine.parseSheetDate("2026年10月13日(2)", ymd)).isNull();
        assertThat(ImportReconEngine.parseSheetDate("SETTIMANA 12-10_17-10", dmy)).isNull();
    }

    @Test
    void aCommaThatIsNotAThousandsSeparatorIsNotGuessed() {
        assertThat(ImportReconEngine.parseNum("1,250.5")).isEqualByComparingTo("1250.5");
        assertThat(ImportReconEngine.parseNum("3,5")).isNull();
        assertThat(ImportReconEngine.parseNum(" 7 ")).isEqualByComparingTo("7");
        assertThat(ImportReconEngine.parseNum("5箱")).isNull();
    }

    // ---------- M6: 小计行只由配置排除 ----------

    private static final List<Row> WITH_SUBTOTAL = rows(
            row("日期", "2026-10-13", "班次", "早", "编码", "TB002", "箱数", 6),
            row("日期", "2026-10-13", "班次", "晚", "编码", "TB002", "箱数", 4),
            row("日期", "2026-10-13", "班次", " 小计 ", "编码", "TB002", "箱数", 10));

    @Test
    void p6_configuredSkipValuesRemoveTheSubtotalRowAndCountIt() {
        String skip = DAY_BOX.replace("\"code\"", "\"skipRowValues\":[\"小计\"],\"code\"");
        Result r = new Bench().a(skip, 1, "a.xlsx", "x", WITH_SUBTOTAL)
                .b(SHEET_BOX, 2, "b.xlsx", "2026年10月13日", rows(c("TB002", 10))).all();
        assertThat(r.diffs()).isEmpty();
        assertThat(r.comparedCount()).isEqualTo(1);
        assertThat(counts(r)).containsEntry(Code.ROW_SKIPPED, 1);
    }

    @Test
    void skipValuesMatchTheWholeCellOnlyAndNothingIsSkippedWithoutConfiguration() {
        // 没配 ⇒ 引擎不自作主张
        Result none = new Bench().a(DAY_BOX, 1, "a.xlsx", "x", WITH_SUBTOTAL)
                .b(SHEET_BOX, 2, "b.xlsx", "2026年10月13日", rows(c("TB002", 10))).all();
        assertThat(none.diffs()).hasSize(1);
        // 配了「早」⇒ 只有整格是「早」的行, 「早班」不算
        String skip = DAY_BOX.replace("\"code\"", "\"skipRowValues\":[\"早\"],\"code\"");
        Result r = new Bench().a(skip, 1, "a.xlsx", "x", rows(
                        row("日期", "2026-10-13", "班次", "早班", "编码", "TB002", "箱数", 10)))
                .b(SHEET_BOX, 2, "b.xlsx", "2026年10月13日", rows(c("TB002", 10))).all();
        assertThat(r.comparedCount()).isEqualTo(1);
        assertThat(r.diffs()).isEmpty();
        assertThat(r.notMeasured()).isEmpty();
    }

    // ---------- H4: 丢掉的东西都要计数 ----------

    @Test
    void p9_unknownCodeRowsAreCountedNotSilentlyDropped() {
        Result r = new Bench().a(DAY_BOX, 1, "a.xlsx", "x", rows(w("2026-10-13", "TB002", 10), w("2026-10-13", "TA001", 1),
                        w("2026-10-13", "24010", 1), w("2026-10-13", "TA001", 1), w("2026-10-13", "NEW99", 500)))
                .b(SHEET_BOX, 2, "b.xlsx", "2026年10月13日", rows(c("TB002", 10), c("TA001", 2), c("24010", 1))).all();
        assertThat(r.diffs()).isEmpty();
        assertThat(r.comparedCount()).isEqualTo(3);
        assertThat(counts(r)).containsExactlyEntriesOf(Map.of(Code.ROW_UNKNOWN_CODE, 1));
        assertThat(r.notMeasured().get(0).examples()).singleElement().asString().contains("NEW99", "第5行");
    }

    @Test
    void p12_aDayOnlyOneSideCoversIsCounted() {
        Result r = new Bench().a(DAY_BOX, 1, "a.xlsx", "x", rows(w("2026-10-13", "TB002", 10), w("2026-10-14", "TB002", 300)))
                .b(SHEET_BOX, 2, "b.xlsx", "2026年10月13日", rows(c("TB002", 10))).all();
        assertThat(r.diffs()).isEmpty();
        assertThat(r.comparedCount()).isEqualTo(1);
        assertThat(counts(r)).containsExactlyEntriesOf(Map.of(Code.ONE_SIDED_DATE, 1));
    }

    @Test
    void manyDroppedRowsBecomeOneItemWithACountAndAtMostThreeExamples_gravestReasonFirst() {
        List<Row> many = new ArrayList<>();
        for (int i = 0; i < 40; i++) many.add(new Row(i, w("2026-10-13", "TB002", 1)));
        for (int i = 40; i < 47; i++) many.add(new Row(i, w("2026-10-13", "NEW" + i, 1)));
        Bench b = new Bench().a(DAY_BOX, 1, "a.xlsx", "x", many)
                .b(SHEET_BOX, 2, "b.xlsx", "2026年10月13日", rows(c("TB002", 40)));
        b.nm.add(Code.TRUNCATED, "旧表.xlsx");
        Result r = b.all();
        assertThat(r.notMeasured()).extracting(Item::code).containsExactly(Code.TRUNCATED, Code.ROW_UNKNOWN_CODE);
        assertThat(r.notMeasured().get(1).count()).isEqualTo(7);
        assertThat(r.notMeasured().get(1).examples()).hasSize(ImportReconNotMeasured.MAX_EXAMPLES);
    }

    // ---------- M7: 同源 / 身份 ----------

    @Test
    void p10_aRenamedCopyIsTheSameSourceAndIsNotComparedWithItself() {
        Bench two = new Bench().a(DAY_BOX, 1, "周表.xlsx", "x", rows(w("2026-10-13", "TB002", 10)))
                .a(DAY_BOX, 2, "周表(1).xlsx", "x", rows(w("2026-10-13", "TB002", 10)));
        Result r = two.all();
        assertThat(r.comparedCount()).isZero();
        assertThat(counts(r)).containsOnlyKeys(Code.NO_COUNTERPART);
        // 有了真正的另一份: 副本不算两倍产量, 也不算「说不清」; 触发身份跟着留下来的那份走
        Result withOther = two.b(SHEET_BOX, 3, "b.xlsx", "2026年10月13日", rows(c("TB002", 10))).triggeredBy(1L);
        assertThat(withOther.comparedCount()).isEqualTo(1);
        assertThat(withOther.diffs()).isEmpty();
    }

    @Test
    void twoDifferentFilesOfOneSourceThatBothReportTheSameDayAreAmbiguousNotSummed() {
        Result r = new Bench().a(DAY_BOX, 1, "周表.xlsx", "x", rows(w("2026-10-13", "TB002", 10)))
                .a(DAY_BOX, 2, "周表-改.xlsx", "x", rows(w("2026-10-13", "TB002", 11)))
                .b(SHEET_BOX, 3, "b.xlsx", "2026年10月13日", rows(c("TB002", 10))).all();
        assertThat(r.diffs()).isEmpty();
        assertThat(r.comparedCount()).isZero();
        assertThat(counts(r)).containsEntry(Code.DUP_SOURCE, 1);
    }

    @Test
    void severalSheetsOfOneFileAddUp() {
        Result r = new Bench().a(SHEET_BOX, 1, "a.xlsx", "早班 2026年10月13日", rows(c("TB002", 5)))
                .a(SHEET_BOX, 2, "a.xlsx", "晚班 2026年10月13日", rows(c("TB002", 5)))
                .b(DAY_BOX, 3, "b.xlsx", "x", rows(w("2026-10-13", "TB002", 10))).all();
        assertThat(r.comparedCount()).isEqualTo(1);
        assertThat(r.diffs()).isEmpty();
    }

    @Test
    void p13_blankFileNamesAreNotTheSameFile() {
        Head one = new Head(1, "", "Sheet1", 1, null);
        Head two = new Head(2, "", "Sheet1", 1, null);
        assertThat(ImportReconEngine.latestHeads(List.of(one, two))).containsExactlyInAnyOrder(one, two);
        assertThat(one.label()).startsWith("upload#1");
    }

    @Test
    void p18_regionsOfOneSheetDoNotReplaceEachOtherButAReUploadOfOneRegionDoes() {
        Head r1 = new Head(1, "a.xlsx", "S", 1, "0-9");
        Head r2 = new Head(2, "a.xlsx", "S", 1, "12-20");
        Head r1Again = new Head(3, "a.xlsx", "S", 1, "0-9");
        List<Head> heads = List.of(r1, r2, r1Again);
        List<Head> latest = ImportReconEngine.latestHeads(heads);
        assertThat(latest).containsExactlyInAnyOrder(r2, r1Again);
        assertThat(ImportReconEngine.effectiveTriggers(heads, latest, Set.of(1L))).containsExactly(3L);
    }

    @Test
    void theNewestUploadOfTheSameSheetWinsWhateverTheOrder() {
        Head old = new Head(4, "a.xlsx", "S", 1, null);
        Head fresh = new Head(9, "a.xlsx", "S", 1, null);
        assertThat(ImportReconEngine.latestHeads(List.of(fresh, old))).containsExactly(fresh);
        assertThat(ImportReconEngine.latestHeads(List.of(old, fresh))).containsExactly(fresh);
    }

    // ---------- 表头签名 ----------

    @Test
    void theHeaderSignatureIgnoresOrderCaseAndSpacesButNotTheColumnsThemselves() {
        String s = ImportReconEngine.headerSignature(List.of("Data", "编码", "箱 数"));
        assertThat(ImportReconEngine.headerSignature(List.of("箱数", "DATA", " 编码"))).isEqualTo(s);
        assertThat(ImportReconEngine.headerSignature(List.of("Data", "编码", "箱数", "单价"))).isNotEqualTo(s);
        assertThat(ImportReconEngine.headerSignature(List.of("Data", "编码"))).isNotEqualTo(s);
    }

    // ---------- 能比门 / 容差 / 自动关的依据 ----------

    @Test
    void withoutAUsableBoxFactorTheKgComparisonIsSkippedAndSaidSo() {
        Result r = files(catalog(null), weekly(1), capacity13(2, false), capacity14(3)).all();
        assertThat(r.diffs()).isEmpty();
        assertThat(counts(r)).containsExactlyEntriesOf(Map.of(Code.UNIT, 1));
        assertThat(r.comparedCount()).as("其它产品照常比").isEqualTo(2);
    }

    @Test
    void aMissingQuantityCellIsNotTreatedAsZero() {
        Result r = new Bench().a(DAY_BOX, 1, "a.xlsx", "x", rows(w("2026-10-13", "TB002", null)))
                .b(SHEET_BOX, 2, "b.xlsx", "2026年10月13日", rows(c("TB002", 10))).all();
        assertThat(r.diffs()).isEmpty();
        assertThat(r.comparedCount()).isZero();
        assertThat(counts(r)).containsEntry(Code.UNIT, 1);
    }

    private static Result kg(Object a, Object b) {
        String day = DAY_BOX.replace("箱数", "产量").replace("BOX", "KG");
        String sheet = SHEET_BOX.replace("箱数", "产量").replace("BOX", "KG");
        return new Bench().a(day, 1, "a.xlsx", "x", rows(row("日期", "2026-10-13", "编码", "TB002", "产量", a)))
                .b(sheet, 2, "b.xlsx", "2026年10月13日", rows(row("编码", "TB002", "产量", b))).all();
    }

    @Test
    void kgToleranceIsHalfAKiloOrOnePerMille() {
        assertThat(kg(100, "100.5").diffs()).isEmpty();
        assertThat(kg(100, "100.51").diffs()).hasSize(1);
        assertThat(kg(1000, 1001).diffs()).isEmpty();
        assertThat(kg(1000, 1002).diffs()).hasSize(1);
    }

    @Test
    void onlyKeysMeasuredOnBothSidesCountAsMatched() {
        // TB002 两侧一致 ⇒ 可自动关; TA001 一侧写 0、另一侧没有这一条 ⇒ 不差, 但没有两侧都量到, 不许自动关
        Result r = new Bench().a(DAY_BOX, 1, "a.xlsx", "x", rows(w("2026-10-13", "TB002", 10), w("2026-10-13", "TA001", 0)))
                .b(SHEET_BOX, 2, "b.xlsx", "2026年10月13日", rows(c("TB002", 10))).all();
        assertThat(r.diffs()).isEmpty();
        assertThat(r.matchedKeys()).singleElement().asString().contains("TB002");
    }

    // ---------- 触发范围 / 窗口 ----------

    @Test
    void anUploadTriggeredRunOnlyLooksAtTheDaysThatUploadCovers() {
        Raw w = weekly(1);
        Raw c13 = capacity13(2, false);
        Raw c14 = capacity14(3);
        assertThat(files(catalog(), w, c13, c14).triggeredBy(3L).diffs()).as("只传了 10-14, 不翻 10-13 的旧账").isEmpty();
        assertThat(files(catalog(), w, c13, c14).triggeredBy(3L).comparedCount()).isEqualTo(1);
        assertThat(files(catalog(), w, c13, c14).triggeredBy(2L).diffs()).hasSize(1);
    }

    @Test
    void theDateWindowIsHonoured() {
        Bench b = files(catalog(), weekly(1), capacity13(2, false), capacity14(3));
        Result r = ImportReconEngine.compare(b.sheets, null, b.catalog, D14, D14, b.nm);
        assertThat(r.comparedCount()).isEqualTo(1);
        assertThat(r.diffs()).isEmpty();
        Bench e = files(catalog(), weekly(1), capacity13(2, false), capacity14(3));
        Result empty = ImportReconEngine.compare(e.sheets, null, e.catalog, D14.plusDays(9), D14.plusDays(9), e.nm);
        assertThat(empty.comparedCount()).isZero();
        assertThat(counts(empty)).containsOnlyKeys(Code.NOTHING_COMPARED);
    }

    // ---------- 列配置本身 ----------

    @Test
    void theColumnMapRefusesAnythingItDoesNotUnderstand() {
        for (String bad : List.of("", "[]", "{\"dateFrom\":\"GUESS\",\"code\":\"编码\",\"qty\":[{\"column\":\"箱数\",\"unit\":\"BOX\"}]}",
                DAY_BOX.replace("\"日期\"", "\"\""),
                DAY_BOX.replace("\"编码\"", "null"),
                DAY_BOX.replace("BOX", "EUR"),
                DAY_BOX.replace("[{\"column\":\"箱数\",\"unit\":\"BOX\"}]", "[]"),
                DAY_BOX.replace("\"code\"", "\"amount\":\"金额\",\"code\""),
                DAY_BOX.replace("\"箱数\"", "\" 编码 \""))) {
            assertThatThrownBy(() -> ImportReconColumnMap.parse(bad)).as(bad).isInstanceOf(IllegalArgumentException.class);
        }
        ImportReconColumnMap m = ImportReconColumnMap.parse(WEEKLY_MAP);
        assertThat(m.columns()).containsExactly("Data", "编码", "批号", "箱数");
        assertThat(m.missingFrom(List.of("DATA", "编 码", "箱数"))).containsExactly("批号");
    }
}
