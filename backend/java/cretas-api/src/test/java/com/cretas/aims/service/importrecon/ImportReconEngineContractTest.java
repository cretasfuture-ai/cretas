package com.cretas.aims.service.importrecon;

import com.cretas.aims.service.importrecon.ImportReconEngine.DiffDraft;
import com.cretas.aims.service.importrecon.ImportReconEngine.NotMeasured;
import com.cretas.aims.service.importrecon.ImportReconEngine.Product;
import com.cretas.aims.service.importrecon.ImportReconEngine.Result;
import com.cretas.aims.service.importrecon.ImportReconEngine.Row;
import com.cretas.aims.service.importrecon.ImportReconEngine.SourceSheet;
import org.junit.jupiter.api.Test;

import java.math.BigDecimal;
import java.time.LocalDate;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * 文件×文件产量对账引擎 (B468 S1 F3)。样本是自造的脱敏小样: 产品「测试包 A / B」, 编码 TA001 / TB002 自造,
 * 形状照味美那两份表: 周生产表 (Data 为 Excel 序列号且只在每日首行 + 批号 + 箱数) 与
 * 产能分析表 (每天一个 sheet, 日期只在 sheet 名里; 产品编号 / 早 / 晚 / 合计 / 折合公斤数, 外加一行备注原文)。
 *
 * <p>26.6 = 5 箱 × 5.32 kg/箱 (测试包 A)。
 */
class ImportReconEngineContractTest {

    private static final String WEEKLY = "周生产表.xlsx";
    private static final String CAPACITY = "产能分析表.xlsx";
    private static final LocalDate D13 = LocalDate.of(2026, 10, 13);
    private static final LocalDate D14 = LocalDate.of(2026, 10, 14);
    private static final String NOTE = "PS：另试包装：生产5箱 测试包A L:261013 5箱。";

    private static Map<String, Product> catalog() {
        return catalog(new BigDecimal("5.32"));
    }

    private static Map<String, Product> catalog(BigDecimal kgPerBoxA) {
        Map<String, Product> m = new HashMap<>();
        m.put("TA001", new Product("pt-a", "TA001", "测试包 A", kgPerBoxA));
        m.put("TB002", new Product("pt-b", "TB002", "测试包 B", new BigDecimal("4.2")));
        return m;
    }

    private static long serial(LocalDate d) {
        return ChronoUnit.DAYS.between(LocalDate.of(1899, 12, 30), d);
    }

    private static Map<String, Object> row(Object... kv) {
        Map<String, Object> m = new LinkedHashMap<>();
        for (int i = 0; i < kv.length; i += 2) m.put((String) kv[i], kv[i + 1]);
        return m;
    }

    /** 周生产表: 日期是序列号, 只在每日首行, 其余行留空 (需向下填充)。10-13 有 TB002 10 箱 + TA001 5 箱。 */
    private static SourceSheet weekly(long uploadId) {
        List<Row> rows = new ArrayList<>();
        rows.add(new Row(0, row("Data", serial(D13), "编码", "TB002", "批号", "261013-TB002", "箱数", 10)));
        rows.add(new Row(1, row("Data", null, "编码", "TA001", "批号", "261013-TA001", "箱数", 5)));
        rows.add(new Row(2, row("Data", serial(D14), "编码", "TB002", "批号", "261014", "箱数", 8)));
        return new SourceSheet(uploadId, WEEKLY, "SETTIMANA 12-10_17-10", rows);
    }

    /** 产能分析表 10-13 那一页: 没有 TA001, 末尾有一行备注原文。日期只在 sheet 名里。 */
    private static SourceSheet capacity13(long uploadId, boolean withTa001) {
        List<Row> rows = new ArrayList<>();
        rows.add(new Row(0, row("产品编号", "TB002", "早", 6, "晚", 4, "合计", 10, "折合公斤数", 42.0)));
        if (withTa001) {
            rows.add(new Row(1, row("产品编号", "TA001", "早", 3, "晚", 2, "合计", 5, "折合公斤数", 26.6)));
        }
        rows.add(new Row(2, row("产品编号", NOTE)));
        return new SourceSheet(uploadId, CAPACITY, "2026年10月13日", rows);
    }

    private static SourceSheet capacity14(long uploadId) {
        List<Row> rows = new ArrayList<>();
        rows.add(new Row(0, row("产品编号", "TB002", "早", 5, "晚", 3, "合计", 8, "折合公斤数", 33.6)));
        return new SourceSheet(uploadId, CAPACITY, "2026年10月14日", rows);
    }

    private static Result run(List<SourceSheet> sheets, Map<String, Product> catalog) {
        return new ImportReconEngine().analyze(sheets, Set.of(), catalog, null, null);
    }

    // ---------- 验收 1: 两份文件 → 恰 1 条, 差 26.6kg, 两侧出处齐, 线索带备注原文 ----------

    @Test
    void twoFilesYieldExactlyOneDiffOf26Point6KgWithBothSidesAndTheNoteQuote() {
        Result r = run(List.of(weekly(1), capacity13(2, false), capacity14(3)), catalog());

        assertThat(r.diffs()).hasSize(1);
        DiffDraft d = r.diffs().get(0);
        assertThat(d.bizDate()).isEqualTo(D13);
        assertThat(d.productCode()).isEqualTo("TA001");
        assertThat(d.productTypeId()).isEqualTo("pt-a");
        assertThat(d.unit()).isEqualTo("kg");
        assertThat(d.diffValue().abs()).isEqualByComparingTo("26.6");
        assertThat(d.lotNo()).contains("261013-TA001");
        // 两侧: 文件名 + sheet 名 + 行 (只抽日期 / 产品 / 批号 / 数量列)
        assertThat(d.sideAJson() + d.sideBJson()).contains(WEEKLY, CAPACITY, "SETTIMANA 12-10_17-10", "批号=261013-TA001");
        // 缺记录写「没有这一条」(present=false, value=null), 不写 0
        String capacitySide = d.sideAJson().contains("\"fileName\":\"" + CAPACITY + "\"") ? d.sideAJson() : d.sideBJson();
        assertThat(capacitySide).contains("\"present\":false").contains("\"value\":null");
        // 可能原因线索: 备注原文
        assertThat(d.causesJson()).contains("NOTE_QUOTE").contains(NOTE).contains("2026年10月13日");
        // 比到了: 10-13 两个产品 + 10-14 一个产品
        assertThat(r.comparedCount()).isEqualTo(3);
        assertThat(r.notMeasured()).isEmpty();
    }

    @Test
    void theSameInputsGiveTheSameDedupKeyAndFingerprintSoReRunsDoNotDuplicate() {
        Result first = run(List.of(weekly(1), capacity13(2, false), capacity14(3)), catalog());
        // 周生产表被重传两次 (uploadId 变大), 内容不变: 只认最新一次, key 与指纹不变
        Result again = run(List.of(weekly(1), capacity13(2, false), capacity14(3), weekly(11), weekly(12)), catalog());
        assertThat(again.diffs()).hasSize(1);
        assertThat(again.diffs().get(0).dedupKey()).isEqualTo(first.diffs().get(0).dedupKey());
        assertThat(again.diffs().get(0).fingerprint()).isEqualTo(first.diffs().get(0).fingerprint());
    }

    // ---------- 验收 2: 补齐后 0 条, 且确实比过 ----------

    @Test
    void whenTheMissingRowIsAddedThereAreZeroDiffsButTheComparisonDidRun() {
        Result r = run(List.of(weekly(1), capacity13(2, true), capacity14(3)), catalog());
        assertThat(r.diffs()).isEmpty();
        assertThat(r.comparedCount()).isGreaterThan(0);
        assertThat(r.notMeasured()).isEmpty();
    }

    // ---------- 验收 3: 只传一份 → 没核 ----------

    @Test
    void aSingleFileIsNotMeasuredAndReportsNothing() {
        Result r = run(List.of(weekly(1)), catalog());
        assertThat(r.diffs()).isEmpty();
        assertThat(r.comparedCount()).isZero();
        assertThat(r.notMeasured()).extracting(NotMeasured::reason).anyMatch(s -> s.contains("没有可比的另一份来源"));
    }

    // ---------- 验收 4: 编码命中 <80% 不报 (80% 恰好可以) ----------

    private static SourceSheet capacityWithCodeHit(long uploadId, int hits, int total) {
        List<Row> rows = new ArrayList<>();
        for (int i = 0; i < total; i++) {
            String code = i < hits ? "TB002" : "ZZ9" + i;
            rows.add(new Row(i, row("产品编号", code, "合计", 10, "折合公斤数", 42.0)));
        }
        return new SourceSheet(uploadId, CAPACITY, "2026年10月13日", rows);
    }

    @Test
    void aCodeColumnThatHitsUnderEightyPercentIsNotUsedAndNothingIsReported() {
        Result r = run(List.of(weekly(1), capacityWithCodeHit(2, 3, 4)), catalog());   // 75%
        assertThat(r.diffs()).isEmpty();
        assertThat(r.comparedCount()).isZero();
        assertThat(r.notMeasured()).extracting(NotMeasured::reason).anyMatch(s -> s.contains("命中 75%"));
    }

    @Test
    void aCodeColumnThatHitsExactlyEightyPercentIsUsed() {
        Result r = run(List.of(weekly(1), capacityWithCodeHit(2, 4, 5)), catalog());   // 80%
        assertThat(r.comparedCount()).isGreaterThan(0);
        assertThat(r.notMeasured()).extracting(NotMeasured::reason).noneMatch(s -> s.contains("命中"));
    }

    @Test
    void longNoteTextInTheCodeColumnDoesNotLowerTheHitRate() {
        // 2 个编码 + 1 行长备注: 备注不是「像编码的单元格」, 不拖低命中率 (2/2 而不是 2/3)
        SourceSheet s = capacity13(2, true);
        assertThat(run(List.of(weekly(1), s), catalog()).notMeasured()).isEmpty();
    }

    // ---------- 日期: 向下填充 / sheet 名 ----------

    @Test
    void blankDateCellsInheritTheDateAboveSoTheSecondRowOfTheDayIsStillCounted() {
        // 10-13 的 TA001 在周生产表里日期格是空的; 不向下填充它就丢了, 26.6kg 就报不出来
        Result r = run(List.of(weekly(1), capacity13(2, false), capacity14(3)), catalog());
        assertThat(r.diffs()).extracting(DiffDraft::productCode).containsExactly("TA001");
    }

    @Test
    void aSheetNameWithoutAFullDateAndNoDateColumnIsNotMeasuredWithAReason() {
        SourceSheet noDate = new SourceSheet(2, CAPACITY, "SETTIMANA 12-10_17-10", List.of(
                new Row(0, row("产品编号", "TB002", "合计", 10, "折合公斤数", 42.0))));
        Result r = run(List.of(weekly(1), noDate), catalog());
        assertThat(r.diffs()).isEmpty();
        assertThat(r.notMeasured()).extracting(NotMeasured::reason).anyMatch(s -> s.contains("没有可识别的日期列"));
    }

    @Test
    void excelSerialAndTextDatesBothParse() {
        assertThat(ImportReconEngine.parseDate(serial(D13))).isEqualTo(D13);
        assertThat(ImportReconEngine.parseDate((double) serial(D13))).isEqualTo(D13);
        assertThat(ImportReconEngine.parseDate("2026-10-13")).isEqualTo(D13);
        assertThat(ImportReconEngine.parseDate("2026/10/13 00:00:00")).isEqualTo(D13);
        assertThat(ImportReconEngine.parseDate("2026年10月13日")).isEqualTo(D13);
        // 不是日期的一律 null: 小整数、批号、残缺的 sheet 名
        assertThat(ImportReconEngine.parseDate(5)).isNull();
        assertThat(ImportReconEngine.parseDate(261013)).isNull();
        assertThat(ImportReconEngine.parseDate("SETTIMANA 12-10_17-10")).isNull();
    }

    // ---------- 能比门: 单位 / 箱规 ----------

    @Test
    void withoutAUsableBoxFactorTheKgComparisonIsSkippedAndSaidSo() {
        // 测试包 A 没有箱规: 箱数换不成 kg, 另一份只有 kg ⇒ 不比 (不能把 5 箱当 0kg 或当 5kg)
        Result r = run(List.of(weekly(1), capacity13(2, false), capacity14(3)), catalog(null));
        assertThat(r.diffs()).isEmpty();
        assertThat(r.notMeasured()).extracting(NotMeasured::reason)
                .anyMatch(s -> s.contains("TA001") && s.contains("没核"));
        // 其它产品照常比
        assertThat(r.comparedCount()).isGreaterThan(0);
    }

    @Test
    void quantityColumnsWithoutAUnitInTheirNamesAreNotMeasured() {
        SourceSheet a = new SourceSheet(1, WEEKLY, "x", List.of(
                new Row(0, row("日期", "2026-10-13", "编码", "TB002", "数量", 10))));
        SourceSheet b = new SourceSheet(2, CAPACITY, "2026年10月13日", List.of(
                new Row(0, row("产品编号", "TB002", "合计", 10))));
        Result r = run(List.of(a, b), catalog());
        assertThat(r.diffs()).isEmpty();
        assertThat(r.comparedCount()).isZero();
        assertThat(r.notMeasured()).extracting(NotMeasured::reason).anyMatch(s -> s.contains("单位不明不比"));
    }

    @Test
    void whenBothFilesCountBoxesTheyAreComparedInBoxes() {
        SourceSheet a = new SourceSheet(1, WEEKLY, "x", List.of(
                new Row(0, row("日期", "2026-10-13", "编码", "TB002", "箱数", 10))));
        SourceSheet b = new SourceSheet(2, CAPACITY, "2026年10月13日", List.of(
                new Row(0, row("产品编号", "TB002", "合计(箱)", 9))));
        Result r = run(List.of(a, b), catalog());
        assertThat(r.diffs()).hasSize(1);
        assertThat(r.diffs().get(0).unit()).isEqualTo("箱");
        assertThat(r.diffs().get(0).diffValue().abs()).isEqualByComparingTo("1");
    }

    @Test
    void aSpecColumnWithKgPerBoxInItsNameIsNeverTakenAsAQuantity() {
        SourceSheet a = new SourceSheet(1, WEEKLY, "x", List.of(
                new Row(0, row("日期", "2026-10-13", "编码", "TB002", "规格(kg/箱)", 4.2))));
        SourceSheet b = new SourceSheet(2, CAPACITY, "2026年10月13日", List.of(
                new Row(0, row("产品编号", "TB002", "折合公斤数", 42.0))));
        Result r = run(List.of(a, b), catalog());
        assertThat(r.comparedCount()).isZero();
    }

    // ---------- 日期窗口 / 覆盖期 ----------

    @Test
    void onlyDatesCoveredByBothFilesAreComparedAndTheWindowIsHonoured() {
        // 周生产表有 10-13、10-14; 产能表只有 10-14 ⇒ 10-13 的 TA001 不报 (只一份覆盖)
        Result r = run(List.of(weekly(1), capacity14(3)), catalog());
        assertThat(r.diffs()).isEmpty();
        assertThat(r.comparedCount()).isEqualTo(1);
        // 窗口排除 10-14 后没有可比日期
        Result w = new ImportReconEngine().analyze(List.of(weekly(1), capacity14(3)), Set.of(), catalog(), D13, D13);
        assertThat(w.comparedCount()).isZero();
        assertThat(w.notMeasured()).extracting(NotMeasured::reason).anyMatch(s -> s.contains("没有同时覆盖的日期"));
    }
}
