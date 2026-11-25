package com.cretas.aims.service.importrecon;

import com.cretas.aims.service.importrecon.ImportReconNotMeasured.Code;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.time.LocalDate;
import java.util.ArrayList;
import java.util.Collection;
import java.util.HashMap;
import java.util.HexFormat;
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
 * 文件×文件产量对账 (设计 §3 F3) 的纯计算层。⛔ 不猜列、不猜来源角色、不看文件名、不用模型:
 * 只处理表头签名命中本厂已启用来源配置 ({@link Profile}) 的表, 只取配置点名的列 (金额列、备注列结构上读不到)。
 *
 * <p>一个配置 = 一个来源; 只在不同来源之间互比。过不了「能不能比」门的一律进 {@link ImportReconNotMeasured}
 * 带计数, ⛔ 不报差异也不当「没问题」。缺记录写「没有这一条」(present=false), ⛔ 不写 0。
 */
public final class ImportReconEngine {

    public static final String RULE_F3 = "F3_FILE_FILE";
    /** 配置的编码列与产品库的命中率下限: 只用来发现「配置对不上产品库」, 不用来选列。 */
    public static final double CODE_HIT_MIN = 0.80;
    /** 算表头签名看的行数: 存配置与匹配上传用同一个数。 */
    public static final int HEADER_SAMPLE_ROWS = 20;
    static final int MAX_CODE_LENGTH = 20;
    static final int MAX_ROW_EXCERPTS = 5;
    private static final BigDecimal BOX_EPS = new BigDecimal("0.0001");
    private static final BigDecimal KG_ABS_TOL = new BigDecimal("0.5");
    private static final BigDecimal KG_REL_TOL = new BigDecimal("0.001");

    private static final ObjectMapper JSON = new ObjectMapper();

    private ImportReconEngine() {
    }

    // ---------- 输入 / 输出 ----------

    /** index 为库里的 row_index (0 起, 非空数据行序号)。 */
    public record Row(int index, Map<String, Object> data) {
    }

    /** 上传头。region 非空 = 只解析了这张 sheet 的一段 (同一张 sheet 分区域上传互不覆盖)。 */
    public record Head(long uploadId, String fileName, String sheetName, int rowCount, String region) {
        /** 空文件名不能并成「同一份文件」, 用 uploadId 顶上。 */
        public String file() {
            return fileName == null || fileName.isBlank() ? "upload#" + uploadId : fileName;
        }

        public String label() {
            return file() + (sheetName == null || sheetName.isBlank() ? "" : "·" + sheetName);
        }

        String identity() {
            return file() + "\u0000" + sheetName + "\u0000" + region;
        }
    }

    /** 已启用的来源配置。 */
    public record Profile(String signature, boolean independent, ImportReconColumnMap columns) {
    }

    /** kgPerBox 为 null = 没有可信的箱规, 不换算。 */
    public record Product(String id, String code, String name, BigDecimal kgPerBox) {
    }

    public record DiffDraft(String dedupKey, String rule, LocalDate bizDate, String productCode, String productTypeId,
                            String lotNo, String sideAJson, String sideBJson, BigDecimal diffValue, String unit,
                            String causesJson, String fingerprint) {
    }

    /** matchedKeys = 本次两侧都有记录且不差的 dedupKey (自动关闭只认它)。 */
    public record Result(List<DiffDraft> diffs, int comparedCount, Set<String> matchedKeys,
                         List<ImportReconNotMeasured.Item> notMeasured) {
    }

    record Entry(LocalDate date, String code, int rowIndex, String lot, BigDecimal box, BigDecimal kg) {
    }

    /** 一张表抽完之后只剩这些, 原始行不留。 */
    public record Sheet(Head head, Profile profile, List<Entry> entries, String contentHash) {
    }

    // ---------- 表头签名: 存储与匹配只有这一处 ----------

    static String norm(String s) {
        return s == null ? "" : s.replaceAll("[\\s\\u3000\\u00A0]+", "").toUpperCase(Locale.ROOT);
    }

    /** 规范化 (去空白、转大写) 后去重排序再哈希; 列的先后次序不影响。 */
    public static String headerSignature(Collection<String> headers) {
        TreeSet<String> cols = new TreeSet<>();
        for (String h : headers) {
            String n = norm(h);
            if (!n.isEmpty()) cols.add(n);
        }
        return sha256(String.join("\u0001", cols));
    }

    public static Set<String> headersOf(List<Row> sample) {
        Set<String> cols = new LinkedHashSet<>();
        for (Row r : sample) {
            if (r.data() != null) cols.addAll(r.data().keySet());
        }
        return cols;
    }

    /** 同一份文件同一张表 (同一区域) 重传: 只认最新一次, 在读行之前就按上传头去重。 */
    public static List<Head> latestHeads(Collection<Head> heads) {
        Map<String, Head> latest = new LinkedHashMap<>();
        for (Head h : heads) {
            latest.merge(h.identity(), h, (a, b) -> a.uploadId() >= b.uploadId() ? a : b);
        }
        return new ArrayList<>(latest.values());
    }

    /** 触发的上传如果已被同一张表的更新上传取代, 触发身份跟着留下来的那份走。 */
    public static Set<Long> effectiveTriggers(Collection<Head> heads, Collection<Head> latest, Set<Long> triggers) {
        Set<String> touched = new LinkedHashSet<>();
        for (Head h : heads) {
            if (triggers.contains(h.uploadId())) touched.add(h.identity());
        }
        Set<Long> out = new LinkedHashSet<>();
        for (Head h : latest) {
            if (touched.contains(h.identity())) out.add(h.uploadId());
        }
        return out;
    }

    // ---------- 取值 ----------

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

    private static final Pattern THOUSANDS = Pattern.compile("[+-]?\\d{1,3}(,\\d{3})+(\\.\\d+)?");

    /** 逗号只在标准千分位写法里去掉; 「3,5」这种写法说不清就当认不出 (没核), 不当成 35。 */
    static BigDecimal parseNum(Object v) {
        if (v == null) return null;
        try {
            if (v instanceof Number n) return new BigDecimal(n.toString());
            String s = v.toString().trim();
            if (s.isEmpty()) return null;
            return new BigDecimal(THOUSANDS.matcher(s).matches() ? s.replace(",", "") : s);
        } catch (NumberFormatException e) {
            return null;
        }
    }

    private static final String YMD = "(\\d{4})\\s*[-/.年]\\s*(\\d{1,2})\\s*[-/.月]\\s*(\\d{1,2})\\s*日?";
    private static final String DMY = "(\\d{1,2})\\s*[-/.]\\s*(\\d{1,2})\\s*[-/.]\\s*(\\d{4})";
    private static final String TIME = "(?:[T\\s]+\\d{1,2}:\\d{2}(?::\\d{2}(?:\\.\\d+)?)?Z?)?";
    private static final Pattern YMD_CELL = Pattern.compile(YMD + TIME);
    private static final Pattern DMY_CELL = Pattern.compile(DMY + TIME);
    private static final Pattern YMD_IN = Pattern.compile("(?<!\\d)" + YMD + "(?!\\d)");
    private static final Pattern DMY_IN = Pattern.compile("(?<!\\d)" + DMY + "(?!\\d)");
    private static final Pattern ANY_DIGIT = Pattern.compile("\\d");
    private static final BigDecimal SERIAL_MIN = new BigDecimal("36526");  // 2000-01-01
    private static final BigDecimal SERIAL_MAX = new BigDecimal("73050");  // 2099-12-31

    /** 整格是一个日期才算 (Excel 序列号 / 年月日; 配置写明 DMY 时另认日月年); 区间、带杂字一律 null。 */
    static LocalDate parseDate(Object v, ImportReconColumnMap.DateFormat fmt) {
        if (v == null) return null;
        try {
            String s = cellText(v);
            if (v instanceof Number || s.matches("\\d{5}")) {
                BigDecimal b = new BigDecimal(v instanceof Number ? v.toString() : s);
                if (b.compareTo(SERIAL_MIN) < 0 || b.compareTo(SERIAL_MAX) > 0) return null;
                return LocalDate.of(1899, 12, 30).plusDays(b.setScale(0, RoundingMode.FLOOR).longValueExact());
            }
            Matcher m = YMD_CELL.matcher(s);
            if (m.matches()) return ymd(m);
            if (fmt == ImportReconColumnMap.DateFormat.DMY) {
                m = DMY_CELL.matcher(s);
                if (m.matches()) return dmy(m);
            }
        } catch (RuntimeException e) {
            return null;
        }
        return null;
    }

    /** sheet 名里恰好一个完整年月日、其余部分没有别的数字才算; 区间 (2026.10.12-10.17) 一律 null。 */
    static LocalDate parseSheetDate(String sheetName, ImportReconColumnMap.DateFormat fmt) {
        if (sheetName == null) return null;
        try {
            Matcher m = YMD_IN.matcher(sheetName);
            boolean isYmd = m.find();
            if (!isYmd) {
                if (fmt != ImportReconColumnMap.DateFormat.DMY) return null;
                m = DMY_IN.matcher(sheetName);
                if (!m.find()) return null;
            }
            String rest = sheetName.substring(0, m.start()) + sheetName.substring(m.end());
            if (ANY_DIGIT.matcher(rest).find()) return null;
            return isYmd ? ymd(m) : dmy(m);
        } catch (RuntimeException e) {
            return null;
        }
    }

    private static LocalDate ymd(Matcher m) {
        return LocalDate.of(Integer.parseInt(m.group(1)), Integer.parseInt(m.group(2)), Integer.parseInt(m.group(3)));
    }

    private static LocalDate dmy(Matcher m) {
        return LocalDate.of(Integer.parseInt(m.group(3)), Integer.parseInt(m.group(2)), Integer.parseInt(m.group(1)));
    }

    // ---------- 单张 sheet 抽取 (分页喂入, 不留原始行) ----------

    public static final class SheetExtractor {
        private final Head head;
        private final Profile profile;
        private final ImportReconColumnMap map;
        private final Map<String, Product> catalog;
        private final MessageDigest digest;
        private final List<Entry> entries = new ArrayList<>();
        private final ImportReconNotMeasured dropped = new ImportReconNotMeasured();
        private LocalDate last;
        private int rows;
        private int codeLike;
        private int hits;

        public SheetExtractor(Head head, Profile profile, Map<String, Product> catalog) {
            this.head = head;
            this.profile = profile;
            this.map = profile.columns();
            this.catalog = catalog;
            try {
                this.digest = MessageDigest.getInstance("SHA-256");
            } catch (NoSuchAlgorithmException e) {
                throw new IllegalStateException(e);
            }
            this.last = map.dateFrom() == ImportReconColumnMap.DateFrom.SHEET_NAME
                    ? parseSheetDate(head.sheetName(), map.dateFormat()) : null;
        }

        public int rows() {
            return rows;
        }

        public void accept(List<Row> page) {
            for (Row r : page) {
                rows++;
                if (r.data() != null) accept(r);
            }
        }

        private void accept(Row r) {
            Map<String, Object> byNorm = new HashMap<>();
            r.data().forEach((k, v) -> byNorm.put(norm(k), v));
            digest.update(toJson(new TreeMap<>(byNorm)).getBytes(StandardCharsets.UTF_8));

            if (!map.skipRowValues().isEmpty()
                    && r.data().values().stream().anyMatch(v -> map.skipRowValues().contains(norm(cellText(v))))) {
                drop(Code.ROW_SKIPPED, r, null);
                return;
            }
            // 向下填充: 空格沿用上一个日期; 非空但认不出 ⇒ 清零, 后面的空格不许继续沿用旧日期
            if (map.dateFrom() == ImportReconColumnMap.DateFrom.COLUMN) {
                Object v = get(byNorm, map.date());
                if (!blank(v)) last = parseDate(v, map.dateFormat());
            }
            String code = norm(cellText(get(byNorm, map.code())));
            boolean looksLikeCode = !code.isEmpty() && code.length() <= MAX_CODE_LENGTH;
            boolean known = looksLikeCode && catalog.containsKey(code);
            if (looksLikeCode) codeLike++;
            if (known) hits++;
            Object boxCell = get(byNorm, map.boxColumn());
            Object kgCell = get(byNorm, map.kgColumn());
            if (!known) {
                // 既不像编码也没有数量的行 (备注 / 空行) 不是数据行; 其余都要计数
                if (looksLikeCode || !blank(boxCell) || !blank(kgCell)) {
                    drop(Code.ROW_UNKNOWN_CODE, r, looksLikeCode ? code : null);
                }
                return;
            }
            if (last == null) {
                drop(Code.ROW_BAD_DATE, r, code);
                return;
            }
            String lot = cellText(get(byNorm, map.lot()));
            entries.add(new Entry(last, code, r.index(), lot.isEmpty() ? null : lot, parseNum(boxCell), parseNum(kgCell)));
        }

        private void drop(Code c, Row r, String code) {
            dropped.add(c, head.label() + " 第" + (r.index() + 1) + "行" + (code == null ? "" : " " + code));
        }

        private static Object get(Map<String, Object> byNorm, String column) {
            return column == null ? null : byNorm.get(norm(column));
        }

        /** @return null = 整张表没核 (原因已记进 nm) */
        public Sheet finish(ImportReconNotMeasured nm) {
            if (codeLike == 0 || (double) hits / codeLike < CODE_HIT_MIN) {
                nm.add(Code.CODE_HIT_LOW, head.label() + " (" + hits + "/" + codeLike + ")");
                return null;
            }
            if (map.dateFrom() == ImportReconColumnMap.DateFrom.SHEET_NAME && last == null) {
                nm.add(Code.SHEET_NO_DATE, head.label());
                return null;
            }
            nm.addAll(dropped);
            return new Sheet(head, profile, entries, HexFormat.of().formatHex(digest.digest()));
        }
    }

    // ---------- 来源汇总 ----------

    private static final class KeyAgg {
        BigDecimal box;
        BigDecimal kg;
        boolean boxComplete = true;
        boolean kgComplete = true;
        final Set<String> lots = new LinkedHashSet<>();
        final Set<String> files = new TreeSet<>();
        final List<Entry> rows = new ArrayList<>();
        Head head;
    }

    /** 一个来源 = 一个配置下的全部表; 同一份文件的多张表 (早班 / 晚班) 相加, 不同文件写同一键则说不清、不比。 */
    private static final class Source {
        final Profile profile;
        final List<Sheet> sheets = new ArrayList<>();
        final TreeMap<LocalDate, TreeMap<String, KeyAgg>> days = new TreeMap<>();
        final Map<LocalDate, TreeSet<String>> filesOfDay = new HashMap<>();

        Source(Profile profile) {
            this.profile = profile;
        }

        boolean hasBox() {
            return profile.columns().boxColumn() != null;
        }

        boolean hasKg() {
            return profile.columns().kgColumn() != null;
        }
    }

    private static Source fold(Profile profile, List<Sheet> sheets) {
        Source src = new Source(profile);
        for (Sheet s : sheets) {
            src.sheets.add(s);
            String file = s.head().file();
            for (Entry e : s.entries()) {
                src.filesOfDay.computeIfAbsent(e.date(), d -> new TreeSet<>()).add(file);
                KeyAgg k = src.days.computeIfAbsent(e.date(), d -> new TreeMap<>())
                        .computeIfAbsent(e.code(), c -> new KeyAgg());
                if (k.head == null) k.head = s.head();
                k.files.add(file);
                if (e.box() == null) k.boxComplete = false;
                else k.box = k.box == null ? e.box() : k.box.add(e.box());
                if (e.kg() == null) k.kgComplete = false;
                else k.kg = k.kg == null ? e.kg() : k.kg.add(e.kg());
                if (e.lot() != null) k.lots.add(e.lot());
                k.rows.add(e);
            }
        }
        return src;
    }

    /**
     * 同一来源里改了文件名再传的同一份内容 (表名 + 内容行哈希相同) 视为同源, 只留最新; 触发身份跟着留下来的那份走。
     * 同一份文件内的表不去重 (早班表与晚班表可能恰好一样)。
     */
    private static List<Sheet> dropCopies(List<Sheet> sheets, Set<Long> triggers) {
        Map<String, List<Sheet>> kept = new LinkedHashMap<>();
        for (Sheet s : sheets) {
            List<Sheet> same = kept.computeIfAbsent(s.contentHash() + "\u0000" + s.head().sheetName(), k -> new ArrayList<>());
            Sheet copy = same.stream().filter(x -> !x.head().file().equals(s.head().file())).findFirst().orElse(null);
            if (copy == null) {
                same.add(s);
                continue;
            }
            Sheet keep = s.head().uploadId() > copy.head().uploadId() ? s : copy;
            Sheet drop = keep == s ? copy : s;
            if (triggers.contains(drop.head().uploadId())) triggers.add(keep.head().uploadId());
            same.set(same.indexOf(copy), keep);
        }
        return kept.values().stream().flatMap(List::stream).toList();
    }

    // ---------- 主入口 ----------

    /**
     * @param sheets   已抽取的来源表 (来自 {@link SheetExtractor})
     * @param triggers 触发这次对账的 uploadId; null = 本厂全部来源互比 (手动跑)
     * @param catalog  本厂产品 (key = 规范化后的编码)
     * @param from     可选日期窗口起
     * @param to       可选日期窗口止
     */
    public static Result compare(List<Sheet> sheets, Set<Long> triggers, Map<String, Product> catalog,
                                 LocalDate from, LocalDate to, ImportReconNotMeasured nm) {
        Set<Long> effective = triggers == null ? new LinkedHashSet<>() : new LinkedHashSet<>(triggers);
        TreeMap<String, List<Sheet>> bySignature = new TreeMap<>();
        for (Sheet s : sheets) bySignature.computeIfAbsent(s.profile().signature(), x -> new ArrayList<>()).add(s);
        List<Source> sources = new ArrayList<>();
        for (List<Sheet> group : bySignature.values()) {
            sources.add(fold(group.get(0).profile(), dropCopies(group, effective)));
        }
        Comparison c = new Comparison(catalog, nm);
        for (int i = 0; i < sources.size(); i++) {
            for (int j = i + 1; j < sources.size(); j++) {
                TreeSet<LocalDate> scope = scope(sources.get(i), sources.get(j), triggers == null ? null : effective);
                if (from != null) scope.removeIf(d -> d.isBefore(from));
                if (to != null) scope.removeIf(d -> d.isAfter(to));
                c.pair(sources.get(i), sources.get(j), scope);
            }
        }
        if (sources.size() == 1 && (triggers == null
                || sources.get(0).sheets.stream().anyMatch(s -> effective.contains(s.head().uploadId())))) {
            nm.add(Code.NO_COUNTERPART, sources.get(0).sheets.get(0).head().file());
        }
        if (c.compared == 0 && nm.isEmpty()) nm.add(Code.NOTHING_COMPARED, null);
        return new Result(c.diffs, c.compared, c.matched, nm.items());
    }

    /** 这一对来源要看的日期: 手动跑看全部; 上传触发只看触发表覆盖的起止之间 (含中间漏掉的日子), 不翻旧账。 */
    private static TreeSet<LocalDate> scope(Source a, Source b, Set<Long> triggers) {
        TreeSet<LocalDate> all = new TreeSet<>(a.days.keySet());
        all.addAll(b.days.keySet());
        if (triggers == null) return all;
        TreeSet<LocalDate> touched = new TreeSet<>();
        for (Source s : List.of(a, b)) {
            for (Sheet sh : s.sheets) {
                if (triggers.contains(sh.head().uploadId())) sh.entries().forEach(e -> touched.add(e.date()));
            }
        }
        if (touched.isEmpty()) return new TreeSet<>();
        return new TreeSet<>(all.subSet(touched.first(), true, touched.last(), true));
    }

    // ---------- F3 比较 ----------

    private record Cmp(String unit, BigDecimal aVal, BigDecimal bVal, BigDecimal diff, boolean differs) {
    }

    private static final class Comparison {
        final Map<String, Product> catalog;
        final ImportReconNotMeasured nm;
        final List<DiffDraft> diffs = new ArrayList<>();
        final Set<String> matched = new LinkedHashSet<>();
        int compared;

        Comparison(Map<String, Product> catalog, ImportReconNotMeasured nm) {
            this.catalog = catalog;
            this.nm = nm;
        }

        void pair(Source a, Source b, Set<LocalDate> scope) {
            for (LocalDate d : scope) {
                Map<String, KeyAgg> da = a.days.get(d);
                Map<String, KeyAgg> db = b.days.get(d);
                if (da == null || db == null) {
                    nm.add(Code.ONE_SIDED_DATE, d + " " + (da != null ? a : b).filesOfDay.get(d).first());
                    continue;
                }
                Set<String> codes = new TreeSet<>(da.keySet());
                codes.addAll(db.keySet());
                for (String code : codes) one(a, b, d, code, da.get(code), db.get(code));
            }
        }

        private void one(Source a, Source b, LocalDate d, String code, KeyAgg ka, KeyAgg kb) {
            for (KeyAgg k : new KeyAgg[]{ka, kb}) {
                if (k != null && k.files.size() > 1) {
                    nm.add(Code.DUP_SOURCE, d + " " + code + " " + String.join(" / ", k.files));
                    return;
                }
            }
            Product p = catalog.get(code);
            Cmp cmp = comparable(a, b, ka, kb, p);
            if (cmp == null) {
                nm.add(Code.UNIT, d + " " + code);
                return;
            }
            compared++;
            String dedup = "F3|" + d + "|" + code + "|" + a.profile.signature().substring(0, 12)
                    + "|" + b.profile.signature().substring(0, 12);
            if (cmp.differs()) {
                diffs.add(draft(dedup, a, b, d, code, p, ka, kb, cmp));
            } else if (ka != null && kb != null) {
                matched.add(dedup);
            }
        }
    }

    /**
     * 「能比」门: 两侧 (含缺记录的一侧所在来源) 都得能给出同一单位的数; 过不了返回 null (不报也不算比过)。
     * 箱数两边都有就比箱; 否则比 kg (kg 列, 或箱数×箱规, 没有箱规就没法换算)。
     */
    private static Cmp comparable(Source a, Source b, KeyAgg ka, KeyAgg kb, Product p) {
        boolean boxOk = a.hasBox() && b.hasBox() && (ka == null || (ka.boxComplete && ka.box != null))
                && (kb == null || (kb.boxComplete && kb.box != null));
        if (boxOk) {
            BigDecimal av = ka == null ? BigDecimal.ZERO : ka.box;
            BigDecimal bv = kb == null ? BigDecimal.ZERO : kb.box;
            BigDecimal diff = av.subtract(bv);
            return new Cmp("箱", av, bv, diff, diff.abs().compareTo(BOX_EPS) > 0);
        }
        BigDecimal kgPerBox = p == null ? null : p.kgPerBox();
        BigDecimal ak = kgOf(a, ka, kgPerBox);
        BigDecimal bk = kgOf(b, kb, kgPerBox);
        if (ak == null || bk == null) return null;
        BigDecimal diff = ak.subtract(bk);
        BigDecimal tol = KG_ABS_TOL.max(ak.abs().max(bk.abs()).multiply(KG_REL_TOL));
        return new Cmp("kg", ak, bk, diff, diff.abs().compareTo(tol) > 0);
    }

    /** 这一侧的 kg; null = 给不出 (没有 kg 列又换算不了, 或有数量格是空的)。缺记录按 0 参与相减, 但不落库成 0。 */
    private static BigDecimal kgOf(Source s, KeyAgg k, BigDecimal kgPerBox) {
        if (k == null) return s.hasKg() || (s.hasBox() && kgPerBox != null) ? BigDecimal.ZERO : null;
        if (k.kgComplete && k.kg != null) return k.kg;
        if (k.boxComplete && k.box != null && kgPerBox != null) return k.box.multiply(kgPerBox);
        return null;
    }

    private static DiffDraft draft(String dedup, Source a, Source b, LocalDate d, String code, Product p,
                                   KeyAgg ka, KeyAgg kb, Cmp cmp) {
        Set<String> lots = new LinkedHashSet<>();
        if (ka != null) lots.addAll(ka.lots);
        if (kb != null) lots.addAll(kb.lots);
        String lotNo = lots.isEmpty() ? null : String.join(",", lots);
        BigDecimal diff = cmp.diff().setScale(4, RoundingMode.HALF_UP);
        String fp = sha256(RULE_F3 + "|" + d + "|" + code + "|" + plain(ka, cmp.aVal()) + "|" + plain(kb, cmp.bVal())
                + "|" + cmp.unit());
        // causes 恒为空: S1 不引用备注原文 (备注里可能写着单价)
        return new DiffDraft(dedup, RULE_F3, d, code, p == null ? null : p.id(), lotNo,
                side(a, d, ka, cmp.aVal(), cmp.unit()), side(b, d, kb, cmp.bVal(), cmp.unit()), diff, cmp.unit(), "[]", fp);
    }

    private static String plain(KeyAgg k, BigDecimal v) {
        return k == null ? "null" : v.stripTrailingZeros().toPlainString();
    }

    private static String side(Source s, LocalDate d, KeyAgg k, BigDecimal value, String unit) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("kind", "FILE");
        m.put("fileName", k == null ? String.join(" / ", s.filesOfDay.get(d)) : k.head.file());
        m.put("present", k != null);
        if (k != null) {
            m.put("uploadId", k.head.uploadId());
            m.put("sheetName", k.head.sheetName());
            List<Map<String, Object>> rows = new ArrayList<>();
            for (Entry e : k.rows) {
                if (rows.size() >= MAX_ROW_EXCERPTS) break;
                Map<String, Object> r = new LinkedHashMap<>();
                r.put("index", e.rowIndex() + 1);
                r.put("text", excerpt(e));
                rows.add(r);
            }
            m.put("rows", rows);
            m.put("lots", new ArrayList<>(k.lots));
        }
        // 没有这一条: 不写 0
        m.put("value", k == null ? null : value);
        m.put("unit", unit);
        return toJson(m);
    }

    private static String excerpt(Entry e) {
        StringBuilder ex = new StringBuilder("日期=" + e.date() + " 产品=" + e.code());
        if (e.lot() != null) ex.append(" 批号=").append(e.lot());
        if (e.box() != null) ex.append(" 箱=").append(e.box().stripTrailingZeros().toPlainString());
        if (e.kg() != null) ex.append(" kg=").append(e.kg().stripTrailingZeros().toPlainString());
        return ex.toString();
    }

    private static String toJson(Object o) {
        try {
            return JSON.writeValueAsString(o);
        } catch (JsonProcessingException e) {
            throw new IllegalStateException("序列化对账结果失败", e);
        }
    }

    private static String sha256(String s) {
        try {
            return HexFormat.of().formatHex(
                    MessageDigest.getInstance("SHA-256").digest(s.getBytes(StandardCharsets.UTF_8)));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }
}
