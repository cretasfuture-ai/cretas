package com.cretas.aims.service.importrecon;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.LocalDate;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * 文件×文件产量对账 (设计 §3 F3) 的纯计算层: 只看列的取值, 不看文件名、不写死工序名、不用模型。
 *
 * <p>先过「能不能比」门, 过不了就记 {@link NotMeasured} 并说原因, ⛔ 不报差异也不当「没问题」:
 * <ul>
 *   <li>产品编码列: 去空格后命中本厂产品编码 ≥ 80% (分母只算像编码的短单元格, 备注长句不拖低命中率);</li>
 *   <li>日期: 日期列 ≥ 95% 可解析 (含 Excel 序列号, 空格向下填充), 否则用 sheet 名里完整的年月日;</li>
 *   <li>数量列单位必须能判 (列名含 箱 / CT / kg / 公斤), 箱↔kg 只用产品的箱规, 没有就不换算、不比。</li>
 * </ul>
 * 缺记录写「没有这一条」(present=false), ⛔ 不写 0; 金额列不读。
 */
public final class ImportReconEngine {

    public static final String RULE_F3 = "F3_FILE_FILE";
    public static final double CODE_HIT_MIN = 0.80;
    public static final double DATE_PARSE_MIN = 0.95;
    static final int MAX_NOTE_QUOTE = 200;
    static final int MAX_ROW_EXCERPTS = 5;
    static final int MAX_CAUSES = 3;
    private static final BigDecimal BOX_EPS = new BigDecimal("0.0001");
    private static final BigDecimal KG_ABS_TOL = new BigDecimal("0.5");
    private static final BigDecimal KG_REL_TOL = new BigDecimal("0.001");

    private static final ObjectMapper JSON = new ObjectMapper();

    public ImportReconEngine() {
    }

    // ---------- 输入 / 输出 ----------

    /** index 为库里的 row_index (0 起, 非空数据行序号)。 */
    public record Row(int index, Map<String, Object> data) {
    }

    public record SourceSheet(long uploadId, String fileName, String sheetName, List<Row> rows) {
    }

    /** kgPerBox 为 null = 没有可信的箱规, 不换算。 */
    public record Product(String id, String code, String name, BigDecimal kgPerBox) {
    }

    public record NotMeasured(String source, String reason) {
    }

    public record DiffDraft(String dedupKey, String rule, LocalDate bizDate, String productCode, String productTypeId,
                            String lotNo, String sideAJson, String sideBJson, BigDecimal diffValue, String unit,
                            String causesJson, String fingerprint) {
    }

    public record Result(List<DiffDraft> diffs, int comparedCount, List<NotMeasured> notMeasured) {
    }

    // ---------- 单张 sheet 识别 ----------

    private record Entry(LocalDate date, String code, int rowIndex, String lot, BigDecimal box, BigDecimal kg,
                         String excerpt) {
    }

    private record Note(LocalDate date, List<String> texts) {
    }

    private record SheetData(SourceSheet sheet, List<Entry> entries, List<Note> notes, boolean hasBox, boolean hasKg) {
    }

    /** 识别结果: 成功带数据, 失败带原因。 */
    private record Analysis(SheetData data, String failure) {
    }

    static String norm(String s) {
        return s == null ? "" : s.replaceAll("[\\s\\u3000\\u00A0]+", "").toUpperCase(Locale.ROOT);
    }

    static String cellText(Object v) {
        if (v == null) return "";
        if (v instanceof Number n) {
            BigDecimal b = new BigDecimal(n.toString());
            return b.stripTrailingZeros().scale() <= 0 ? b.toBigInteger().toString() : b.stripTrailingZeros().toPlainString();
        }
        return v.toString().trim();
    }

    private static boolean blank(Object v) {
        return v == null || cellText(v).isEmpty();
    }

    static BigDecimal parseNum(Object v) {
        if (v == null) return null;
        try {
            if (v instanceof Number n) return new BigDecimal(n.toString());
            String s = v.toString().trim().replace(",", "");
            if (s.isEmpty()) return null;
            return new BigDecimal(s);
        } catch (NumberFormatException e) {
            return null;
        }
    }

    private static final Pattern YMD = Pattern.compile("(?<!\\d)(\\d{4})\\s*[-/.年]\\s*(\\d{1,2})\\s*[-/.月]\\s*(\\d{1,2})");
    private static final BigDecimal SERIAL_MIN = new BigDecimal("36526");  // 2000-01-01
    private static final BigDecimal SERIAL_MAX = new BigDecimal("73050");  // 2099-12-31

    static LocalDate parseDate(Object v) {
        if (v == null) return null;
        try {
            if (v instanceof Number || v.toString().trim().matches("\\d{5}(\\.0+)?")) {
                BigDecimal b = v instanceof Number n ? new BigDecimal(n.toString()) : new BigDecimal(v.toString().trim());
                if (b.compareTo(SERIAL_MIN) >= 0 && b.compareTo(SERIAL_MAX) <= 0) {
                    return LocalDate.of(1899, 12, 30).plusDays(b.setScale(0, RoundingMode.FLOOR).longValueExact());
                }
                return null;
            }
            Matcher m = YMD.matcher(v.toString());
            if (m.find()) {
                return LocalDate.of(Integer.parseInt(m.group(1)), Integer.parseInt(m.group(2)), Integer.parseInt(m.group(3)));
            }
        } catch (RuntimeException e) {
            return null;
        }
        return null;
    }

    /** sheet 名里完整的年月日 (如「2026年10月13日」); 不完整 (如 SETTIMANA 12-10_17-10) 一律 null。 */
    static LocalDate parseSheetDate(String sheetName) {
        return sheetName == null ? null : parseDate(sheetName);
    }

    private static List<String> columns(SourceSheet sheet) {
        Set<String> cols = new LinkedHashSet<>();
        for (Row r : sheet.rows()) {
            if (r.data() != null) cols.addAll(r.data().keySet());
        }
        return new ArrayList<>(cols);
    }

    private static final Pattern EXCLUDE_HEADER = Pattern.compile(
            "规格|每箱|单箱|箱规|/箱|每公斤|率|比|价|金额|元|成本|净含量|克重|重量比");
    // 英文缩写要求前后不是字母, 免得 Product 里的 "ct"、Package 里的 "kg" 之类误判成单位
    private static final Pattern BOX_HEADER = Pattern.compile("箱|(?<![A-Za-z])(ct|ctn|carton)(?![A-Za-z])", Pattern.CASE_INSENSITIVE);
    private static final Pattern KG_HEADER = Pattern.compile("(?<![A-Za-z])kg(?![A-Za-z])|公斤|千克", Pattern.CASE_INSENSITIVE);
    private static final Pattern TOTAL_HEADER = Pattern.compile("合计|总计|总数|总量|合|total|sum", Pattern.CASE_INSENSITIVE);
    private static final Pattern LOT_HEADER = Pattern.compile("批号|批次|lot", Pattern.CASE_INSENSITIVE);
    private static final Pattern DATE_HEADER = Pattern.compile("日期|date|data|日|时间", Pattern.CASE_INSENSITIVE);

    private Analysis analyze(SourceSheet sheet, Map<String, Product> catalog) {
        List<Row> rows = sheet.rows();
        if (rows == null || rows.isEmpty()) return new Analysis(null, "这张表没有数据行");
        List<String> cols = columns(sheet);

        // 1. 产品编码列
        String productCol = null;
        double bestRatio = 0;
        for (String c : cols) {
            int codeLike = 0, hit = 0;
            for (Row r : rows) {
                Object v = r.data() == null ? null : r.data().get(c);
                if (blank(v)) continue;
                String t = norm(cellText(v));
                if (t.length() > 20) continue;
                codeLike++;
                if (catalog.containsKey(t)) hit++;
            }
            if (codeLike == 0) continue;
            double ratio = (double) hit / codeLike;
            if (hit > 0 && ratio > bestRatio) {
                bestRatio = ratio;
                productCol = c;
            }
        }
        if (productCol == null) {
            return new Analysis(null, "没有一列的取值像本厂产品编码");
        }
        if (bestRatio < CODE_HIT_MIN) {
            return new Analysis(null, "产品编码命中 " + Math.round(bestRatio * 100) + "% (低于 80%), 无法确认哪列是产品编码");
        }
        final String pcol = productCol;
        boolean[] isProductRow = new boolean[rows.size()];
        String[] codeOfRow = new String[rows.size()];
        int productRows = 0;
        for (int i = 0; i < rows.size(); i++) {
            Object v = rows.get(i).data() == null ? null : rows.get(i).data().get(pcol);
            String t = blank(v) ? "" : norm(cellText(v));
            if (!t.isEmpty() && t.length() <= 20 && catalog.containsKey(t)) {
                isProductRow[i] = true;
                codeOfRow[i] = t;
                productRows++;
            }
        }

        // 2. 日期: 日期列 (空格向下填充) 或 sheet 名
        String dateCol = null;
        LocalDate[] dateOfRow = null;
        double bestDateRatio = 0;
        for (String c : cols) {
            if (c.equals(pcol)) continue;
            LocalDate[] filled = fillDates(rows, c);
            int ok = 0;
            for (int i = 0; i < rows.size(); i++) if (isProductRow[i] && filled[i] != null) ok++;
            double ratio = productRows == 0 ? 0 : (double) ok / productRows;
            if (ratio < DATE_PARSE_MIN) continue;
            boolean better = dateCol == null
                    || (DATE_HEADER.matcher(c).find() && !DATE_HEADER.matcher(dateCol).find())
                    || (DATE_HEADER.matcher(c).find() == DATE_HEADER.matcher(dateCol).find() && ratio > bestDateRatio);
            if (better) {
                dateCol = c;
                dateOfRow = filled;
                bestDateRatio = ratio;
            }
        }
        if (dateCol == null) {
            LocalDate sheetDate = parseSheetDate(sheet.sheetName());
            if (sheetDate == null) {
                return new Analysis(null, "没有可识别的日期列 (≥95% 能解析), sheet 名里也没有完整的年月日");
            }
            dateOfRow = new LocalDate[rows.size()];
            java.util.Arrays.fill(dateOfRow, sheetDate);
        }

        // 3. 数量列: 单位必须能判
        List<String> boxCands = new ArrayList<>();
        List<String> kgCands = new ArrayList<>();
        for (String c : cols) {
            if (c.equals(pcol) || c.equals(dateCol)) continue;
            if (EXCLUDE_HEADER.matcher(c).find()) continue;
            boolean box = BOX_HEADER.matcher(c).find();
            boolean kg = KG_HEADER.matcher(c).find();
            if (box == kg) continue;
            int numeric = 0, nonEmpty = 0;
            for (int i = 0; i < rows.size(); i++) {
                if (!isProductRow[i]) continue;
                Object v = rows.get(i).data().get(c);
                if (blank(v)) continue;
                nonEmpty++;
                if (parseNum(v) != null) numeric++;
            }
            if (numeric == 0 || numeric < 0.9 * nonEmpty) continue;
            (box ? boxCands : kgCands).add(c);
        }
        String boxCol = pickOne(boxCands);
        String kgCol = pickOne(kgCands);
        if (boxCol == null && kgCol == null) {
            return new Analysis(null, "没有能判断单位的数量列 (列名要含 箱 / kg / 公斤), 单位不明不比");
        }
        String lotCol = null;
        for (String c : cols) {
            if (!c.equals(pcol) && LOT_HEADER.matcher(c).find()) {
                lotCol = c;
                break;
            }
        }

        // 4. 明细 + 备注行
        List<Entry> entries = new ArrayList<>();
        List<Note> notes = new ArrayList<>();
        for (int i = 0; i < rows.size(); i++) {
            Map<String, Object> d = rows.get(i).data();
            if (d == null) continue;
            if (!isProductRow[i]) {
                List<String> texts = new ArrayList<>();
                for (Object v : d.values()) {
                    if (v instanceof String s && !s.isBlank()) texts.add(s.trim());
                }
                if (!texts.isEmpty()) notes.add(new Note(dateOfRow[i], texts));
                continue;
            }
            if (dateOfRow[i] == null) continue;
            BigDecimal box = boxCol == null ? null : parseNum(d.get(boxCol));
            BigDecimal kg = kgCol == null ? null : parseNum(d.get(kgCol));
            String lot = lotCol == null || blank(d.get(lotCol)) ? null : cellText(d.get(lotCol));
            StringBuilder ex = new StringBuilder("日期=" + dateOfRow[i] + " 产品=" + codeOfRow[i]);
            if (lot != null) ex.append(" 批号=").append(lot);
            if (box != null) ex.append(" 箱=").append(box.stripTrailingZeros().toPlainString());
            if (kg != null) ex.append(" kg=").append(kg.stripTrailingZeros().toPlainString());
            entries.add(new Entry(dateOfRow[i], codeOfRow[i], rows.get(i).index(), lot, box, kg, ex.toString()));
        }
        return new Analysis(new SheetData(sheet, entries, notes, boxCol != null, kgCol != null), null);
    }

    /** 同单位多个候选列: 只有一个带「合计」字样就取它, 否则取唯一的那个; 说不清就不取 (单位不明不比)。 */
    private static String pickOne(List<String> cands) {
        if (cands.isEmpty()) return null;
        if (cands.size() == 1) return cands.get(0);
        List<String> totals = cands.stream().filter(c -> TOTAL_HEADER.matcher(c).find()).toList();
        return totals.size() == 1 ? totals.get(0) : null;
    }

    /** 日期只在每日首行时, 空单元格沿用上一个日期 (向下填充)。 */
    private static LocalDate[] fillDates(List<Row> rows, String col) {
        LocalDate[] out = new LocalDate[rows.size()];
        LocalDate last = null;
        for (int i = 0; i < rows.size(); i++) {
            Object v = rows.get(i).data() == null ? null : rows.get(i).data().get(col);
            LocalDate cur;
            if (blank(v)) {
                cur = last;
            } else {
                cur = parseDate(v);
            }
            out[i] = cur;
            if (cur != null) last = cur;
        }
        return out;
    }

    // ---------- 文件级汇总 ----------

    private static final class KeyAgg {
        BigDecimal box;
        BigDecimal kg;
        boolean boxComplete = true;
        boolean kgComplete = true;
        final Set<String> lots = new LinkedHashSet<>();
        final List<Entry> rows = new ArrayList<>();
        final List<SheetData> sheets = new ArrayList<>();
        boolean any;
    }

    private static final class FileData {
        final String name;
        final List<SheetData> sheets = new ArrayList<>();
        final Set<LocalDate> dates = new TreeSet<>();
        final Map<String, KeyAgg> keys = new TreeMap<>();
        boolean hasBox;
        boolean hasKg;
        boolean hasTrigger;

        FileData(String name) {
            this.name = name;
        }

        static String key(LocalDate d, String code) {
            return d + "|" + code;
        }
    }

    private static FileData fold(String name, List<SheetData> sheets, Set<Long> triggers) {
        FileData f = new FileData(name);
        for (SheetData s : sheets) {
            f.sheets.add(s);
            f.hasBox |= s.hasBox();
            f.hasKg |= s.hasKg();
            if (triggers.isEmpty() || triggers.contains(s.sheet().uploadId())) f.hasTrigger = true;
            for (Entry e : s.entries()) {
                f.dates.add(e.date());
                KeyAgg k = f.keys.computeIfAbsent(FileData.key(e.date(), e.code()), x -> new KeyAgg());
                k.any = true;
                if (e.box() == null) k.boxComplete = false;
                else k.box = k.box == null ? e.box() : k.box.add(e.box());
                if (e.kg() == null) k.kgComplete = false;
                else k.kg = k.kg == null ? e.kg() : k.kg.add(e.kg());
                if (e.lot() != null) k.lots.add(e.lot());
                k.rows.add(e);
                if (!k.sheets.contains(s)) k.sheets.add(s);
            }
        }
        return f;
    }

    // ---------- 主入口 ----------

    /**
     * @param sheets   本厂全部可用来源 sheet (同一文件名+sheet 名重复上传时只取 uploadId 最大的)
     * @param triggers 触发这次对账的 uploadId; 空 = 本厂全部来源互比 (手动跑)
     * @param catalog  本厂产品 (key = 规范化后的编码)
     * @param from/to  可选日期窗口
     */
    public Result analyze(List<SourceSheet> sheets, Set<Long> triggers, Map<String, Product> catalog,
                          LocalDate from, LocalDate to) {
        List<NotMeasured> notMeasured = new ArrayList<>();
        // 同文件同 sheet 重传: 只认最新一次
        Map<String, SourceSheet> latest = new LinkedHashMap<>();
        for (SourceSheet s : sheets) {
            String k = s.fileName() + "\u0000" + s.sheetName();
            SourceSheet prev = latest.get(k);
            if (prev == null || s.uploadId() > prev.uploadId()) latest.put(k, s);
        }
        Map<String, List<SheetData>> byFile = new LinkedHashMap<>();
        Map<String, List<String>> failuresByFile = new LinkedHashMap<>();
        Map<String, Boolean> fileHasTriggerSheet = new HashMap<>();
        for (SourceSheet s : latest.values()) {
            boolean trig = triggers.isEmpty() || triggers.contains(s.uploadId());
            if (trig) fileHasTriggerSheet.put(s.fileName(), true);
            Analysis a = analyze(s, catalog);
            if (a.data() != null) {
                byFile.computeIfAbsent(s.fileName(), x -> new ArrayList<>()).add(a.data());
            } else if (trig) {
                failuresByFile.computeIfAbsent(s.fileName(), x -> new ArrayList<>())
                        .add(label(s) + ": " + a.failure());
            }
        }
        // 触发的文件里一张能用的 sheet 都没有 ⇒ 没核, 说原因 (有能用的 sheet 就不为封面页之类刷屏)
        for (Map.Entry<String, List<String>> e : failuresByFile.entrySet()) {
            if (!byFile.containsKey(e.getKey())) {
                List<String> why = e.getValue();
                notMeasured.add(new NotMeasured(e.getKey(), why.size() == 1 ? stripLabel(why.get(0))
                        : stripLabel(why.get(0)) + " (另有 " + (why.size() - 1) + " 张表同样没核)"));
            }
        }

        List<FileData> files = new ArrayList<>();
        for (Map.Entry<String, List<SheetData>> e : byFile.entrySet()) files.add(fold(e.getKey(), e.getValue(), triggers));
        files.sort((x, y) -> x.name.compareTo(y.name));

        List<DiffDraft> diffs = new ArrayList<>();
        int compared = 0;
        for (FileData f : files) {
            if (!f.hasTrigger) continue;
            boolean anyCounterpart = false;
            for (FileData g : files) {
                if (g == f) continue;
                anyCounterpart = true;
                // 同一对只算一次: 两边都是触发文件时由名字靠前的负责
                if (g.hasTrigger && g.name.compareTo(f.name) < 0) continue;
                FileData a = f.name.compareTo(g.name) <= 0 ? f : g;
                FileData b = a == f ? g : f;
                compared += compare(a, b, catalog, from, to, diffs, notMeasured, f);
            }
            if (!anyCounterpart) {
                notMeasured.add(new NotMeasured(f.name, "没有可比的另一份来源 (本厂只有这一份产量表)"));
            }
        }
        if (compared == 0 && notMeasured.isEmpty()) {
            notMeasured.add(new NotMeasured("*", "没有两份来源同时覆盖的日期"));
        }
        return new Result(diffs, compared, notMeasured);
    }

    private static String label(SourceSheet s) {
        return s.fileName() + "·" + s.sheetName();
    }

    private static String stripLabel(String s) {
        int i = s.indexOf(": ");
        return i < 0 ? s : s.substring(0, i) + "：" + s.substring(i + 2);
    }

    // ---------- F3 比较 ----------

    private int compare(FileData a, FileData b, Map<String, Product> catalog, LocalDate from, LocalDate to,
                        List<DiffDraft> out, List<NotMeasured> notMeasured, FileData trigger) {
        Set<LocalDate> common = new TreeSet<>(a.dates);
        common.retainAll(b.dates);
        if (from != null) common.removeIf(d -> d.isBefore(from));
        if (to != null) common.removeIf(d -> d.isAfter(to));
        if (common.isEmpty()) {
            notMeasured.add(new NotMeasured(trigger.name, "和「" + (trigger == a ? b.name : a.name) + "」没有同时覆盖的日期"));
            return 0;
        }
        Set<String> unitSkipped = new TreeSet<>();
        int compared = 0;
        for (LocalDate d : common) {
            Set<String> codes = new TreeSet<>();
            for (String k : a.keys.keySet()) if (k.startsWith(d + "|")) codes.add(k.substring(k.indexOf('|') + 1));
            for (String k : b.keys.keySet()) if (k.startsWith(d + "|")) codes.add(k.substring(k.indexOf('|') + 1));
            for (String code : codes) {
                KeyAgg ka = a.keys.get(FileData.key(d, code));
                KeyAgg kb = b.keys.get(FileData.key(d, code));
                Product p = catalog.get(code);
                Cmp cmp = comparable(a, b, ka, kb, p);
                if (cmp == null) {
                    unitSkipped.add(code);
                    continue;
                }
                compared++;
                if (!cmp.differs()) continue;
                out.add(draft(a, b, d, code, p, ka, kb, cmp));
            }
        }
        for (String code : unitSkipped) {
            notMeasured.add(new NotMeasured(trigger.name, "产品 " + code + " 两份来源的单位对不上, 又没有可信的箱规可换算, 没核"));
        }
        return compared;
    }

    private record Cmp(String unit, BigDecimal aVal, BigDecimal bVal, BigDecimal diff, boolean differs) {
    }

    /**
     * 「能比」门: 两侧 (含缺记录的一侧所在文件) 都得能给出同一单位的数; 过不了返回 null (不报也不算比过)。
     * 箱数两边都有就比箱; 否则比 kg (kg 列, 或箱数×箱规, 没有箱规就没法换算)。
     */
    private Cmp comparable(FileData a, FileData b, KeyAgg ka, KeyAgg kb, Product p) {
        boolean boxOk = a.hasBox && b.hasBox && (ka == null || (ka.boxComplete && ka.box != null))
                && (kb == null || (kb.boxComplete && kb.box != null));
        if (boxOk) {
            BigDecimal av = ka == null ? BigDecimal.ZERO : ka.box;
            BigDecimal bv = kb == null ? BigDecimal.ZERO : kb.box;
            BigDecimal diff = av.subtract(bv);
            return new Cmp("箱", av, bv, diff, diff.abs().compareTo(BOX_EPS) > 0);
        }
        BigDecimal kgPerBox = p == null ? null : p.kgPerBox();
        BigDecimal ak = ka == null ? BigDecimal.ZERO : kgOf(ka, kgPerBox);
        BigDecimal bk = kb == null ? BigDecimal.ZERO : kgOf(kb, kgPerBox);
        boolean aCan = ka != null ? ak != null : a.hasKg || (a.hasBox && kgPerBox != null);
        boolean bCan = kb != null ? bk != null : b.hasKg || (b.hasBox && kgPerBox != null);
        if (!aCan || !bCan || ak == null || bk == null) return null;
        BigDecimal diff = ak.subtract(bk);
        BigDecimal tol = KG_ABS_TOL.max(ak.abs().max(bk.abs()).multiply(KG_REL_TOL));
        return new Cmp("kg", ak, bk, diff, diff.abs().compareTo(tol) > 0);
    }

    private static BigDecimal kgOf(KeyAgg k, BigDecimal kgPerBox) {
        if (k.kgComplete && k.kg != null) return k.kg;
        if (k.boxComplete && k.box != null && kgPerBox != null) return k.box.multiply(kgPerBox);
        return null;
    }

    private DiffDraft draft(FileData a, FileData b, LocalDate d, String code, Product p, KeyAgg ka, KeyAgg kb, Cmp cmp) {
        Set<String> lots = new LinkedHashSet<>();
        if (ka != null) lots.addAll(ka.lots);
        if (kb != null) lots.addAll(kb.lots);
        String lotNo = lots.isEmpty() ? null : String.join(",", lots);
        BigDecimal diff = cmp.diff().setScale(4, RoundingMode.HALF_UP);
        String sideA = side(a, ka, cmp.aVal(), cmp.unit(), p);
        String sideB = side(b, kb, cmp.bVal(), cmp.unit(), p);
        String causes = causes(a, b, d, code, lots);
        String keyHash = shortHash(a.name) + "|" + shortHash(b.name);
        String dedup = "F3|" + d + "|" + code + "|" + keyHash;
        String fp = sha256(RULE_F3 + "|" + d + "|" + code + "|" + plain(cmp.aVal()) + "|" + plain(cmp.bVal()) + "|" + cmp.unit());
        return new DiffDraft(dedup, RULE_F3, d, code, p == null ? null : p.id(), lotNo, sideA, sideB, diff, cmp.unit(),
                causes, fp);
    }

    private static String plain(BigDecimal v) {
        return v == null ? "null" : v.stripTrailingZeros().toPlainString();
    }

    private String side(FileData f, KeyAgg k, BigDecimal value, String unit, Product p) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("kind", "FILE");
        m.put("fileName", f.name);
        m.put("present", k != null);
        if (k != null) {
            SheetData first = k.sheets.get(0);
            m.put("uploadId", first.sheet().uploadId());
            m.put("sheetName", first.sheet().sheetName());
            List<Map<String, Object>> rows = new ArrayList<>();
            for (Entry e : k.rows) {
                if (rows.size() >= MAX_ROW_EXCERPTS) break;
                Map<String, Object> r = new LinkedHashMap<>();
                r.put("index", e.rowIndex() + 1);
                r.put("text", e.excerpt());
                rows.add(r);
            }
            m.put("rows", rows);
            m.put("value", value);
            m.put("unit", unit);
            m.put("lots", new ArrayList<>(k.lots));
        } else {
            // 没有这一条: 不写 0
            m.put("value", null);
            m.put("unit", unit);
        }
        return toJson(m);
    }

    private String causes(FileData a, FileData b, LocalDate d, String code, Set<String> lots) {
        List<String> tokens = new ArrayList<>();
        for (String lot : lots) {
            tokens.add(lot);
            int dash = lot.indexOf('-');
            if (dash >= 4) tokens.add(lot.substring(0, dash));
        }
        tokens.add(code);
        List<Map<String, Object>> out = new ArrayList<>();
        Set<String> seen = new LinkedHashSet<>();
        for (FileData f : List.of(a, b)) {
            for (SheetData s : f.sheets) {
                for (Note n : s.notes()) {
                    if (n.date() == null || !n.date().equals(d)) continue;
                    for (String text : n.texts()) {
                        if (out.size() >= MAX_CAUSES) break;
                        if (!mentions(text, tokens)) continue;
                        String quote = text.length() > MAX_NOTE_QUOTE ? text.substring(0, MAX_NOTE_QUOTE) : text;
                        if (!seen.add(quote)) continue;
                        Map<String, Object> c = new LinkedHashMap<>();
                        c.put("type", "NOTE_QUOTE");
                        c.put("fileName", f.name);
                        c.put("sheet", s.sheet().sheetName());
                        c.put("quote", quote);
                        out.add(c);
                    }
                }
            }
        }
        return toJson(out);
    }

    private static boolean mentions(String text, List<String> tokens) {
        for (String t : tokens) {
            if (t == null || t.length() < 4) continue;
            if (Pattern.compile("(?<![0-9A-Za-z])" + Pattern.quote(t) + "(?![0-9A-Za-z])", Pattern.CASE_INSENSITIVE)
                    .matcher(text).find()) {
                return true;
            }
        }
        return false;
    }

    private static String toJson(Object o) {
        try {
            return JSON.writeValueAsString(o);
        } catch (JsonProcessingException e) {
            throw new IllegalStateException("序列化对账结果失败", e);
        }
    }

    static String shortHash(String s) {
        return sha256(s == null ? "" : s).substring(0, 12);
    }

    static String sha256(String s) {
        try {
            byte[] h = MessageDigest.getInstance("SHA-256").digest(s.getBytes(StandardCharsets.UTF_8));
            StringBuilder sb = new StringBuilder();
            for (byte x : h) sb.append(String.format("%02x", x));
            return sb.toString();
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }
}
