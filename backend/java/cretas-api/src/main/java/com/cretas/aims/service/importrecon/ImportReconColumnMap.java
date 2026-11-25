package com.cretas.aims.service.importrecon;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;

import java.util.ArrayList;
import java.util.Collection;
import java.util.HashSet;
import java.util.Iterator;
import java.util.List;
import java.util.Set;

/**
 * 来源配置里的「哪一列是什么」(import_recon_source_profiles.column_map)。引擎只读这里点名的列, ⛔ 不猜列。
 *
 * <pre>
 * { "dateFrom": "COLUMN" | "SHEET_NAME", "date": "日期列 (COLUMN 时必填)", "dateFormat": "YMD" | "DMY" (默认 YMD),
 *   "code": "产品编码列", "lot": "批号列 (可选)", "qty": [ { "column": "箱数", "unit": "BOX" | "KG" } ],
 *   "skipRowValues": ["小计"] (可选: 任一单元格整格等于这些值的行不计入), "note": "备注列 (可选, S1 不读)" }
 * </pre>
 */
public record ImportReconColumnMap(DateFrom dateFrom, String date, DateFormat dateFormat, String code, String lot,
                                   String boxColumn, String kgColumn, Set<String> skipRowValues) {

    public enum DateFrom { SHEET_NAME, COLUMN }

    public enum DateFormat { YMD, DMY }

    private static final ObjectMapper JSON = new ObjectMapper();
    private static final Set<String> KEYS =
            Set.of("dateFrom", "date", "dateFormat", "code", "lot", "qty", "skipRowValues", "note");

    /** @throws IllegalArgumentException 配置本身不合法, message 可直接给管理员看 */
    public static ImportReconColumnMap parse(String json) {
        JsonNode n;
        try {
            n = JSON.readTree(json == null ? "" : json);
        } catch (Exception e) {
            throw new IllegalArgumentException("列配置不是合法的 JSON");
        }
        return parse(n);
    }

    public static ImportReconColumnMap parse(JsonNode n) {
        if (n == null || !n.isObject()) throw new IllegalArgumentException("列配置必须是一个对象");
        for (Iterator<String> it = n.fieldNames(); it.hasNext(); ) {
            String k = it.next();
            if (!KEYS.contains(k)) throw new IllegalArgumentException("列配置里有不认识的项: " + k);
        }
        DateFrom from = oneOf(DateFrom.class, text(n, "dateFrom"), null, "dateFrom 只能是 COLUMN 或 SHEET_NAME");
        DateFormat fmt = oneOf(DateFormat.class, text(n, "dateFormat"), DateFormat.YMD, "dateFormat 只能是 YMD 或 DMY");
        String date = text(n, "date");
        if (from == DateFrom.COLUMN && date == null) throw new IllegalArgumentException("日期来自列时必须写明日期列");
        String code = text(n, "code");
        if (code == null) throw new IllegalArgumentException("必须写明产品编码列");
        JsonNode qty = n.get("qty");
        if (qty == null || !qty.isArray() || qty.isEmpty()) throw new IllegalArgumentException("至少写明一个数量列");
        String box = null;
        String kg = null;
        for (JsonNode q : qty) {
            String col = text(q, "column");
            String unit = text(q, "unit");
            if (col == null) throw new IllegalArgumentException("数量列没有写列名");
            if ("BOX".equals(unit) && box == null) box = col;
            else if ("KG".equals(unit) && kg == null) kg = col;
            else throw new IllegalArgumentException("数量列的单位只能是 BOX 或 KG, 每种单位最多一列");
        }
        Set<String> skip = new HashSet<>();
        JsonNode s = n.get("skipRowValues");
        if (s != null && !s.isNull()) {
            if (!s.isArray()) throw new IllegalArgumentException("skipRowValues 必须是数组");
            for (JsonNode v : s) {
                String t = v.isTextual() ? ImportReconEngine.norm(v.asText()) : "";
                if (t.isEmpty()) throw new IllegalArgumentException("skipRowValues 里只能放非空文字");
                skip.add(t);
            }
        }
        ImportReconColumnMap m = new ImportReconColumnMap(from, from == DateFrom.COLUMN ? date : null, fmt, code,
                text(n, "lot"), box, kg, Set.copyOf(skip));
        Set<String> seen = new HashSet<>();
        List<String> all = new ArrayList<>(m.columns());
        if (text(n, "note") != null) all.add(text(n, "note"));
        for (String c : all) {
            if (!seen.add(ImportReconEngine.norm(c))) throw new IllegalArgumentException("同一列不能当两种用途: " + c);
        }
        return m;
    }

    /** 引擎会读的全部列 (不含 note: S1 不读备注)。 */
    public List<String> columns() {
        List<String> out = new ArrayList<>();
        for (String c : new String[]{date, code, lot, boxColumn, kgColumn}) {
            if (c != null) out.add(c);
        }
        return out;
    }

    /** 点名的列里不在这份表头上的 (规范化后比)。 */
    public List<String> missingFrom(Collection<String> headers) {
        Set<String> have = new HashSet<>();
        for (String h : headers) have.add(ImportReconEngine.norm(h));
        return columns().stream().filter(c -> !have.contains(ImportReconEngine.norm(c))).toList();
    }

    private static String text(JsonNode n, String key) {
        JsonNode v = n.get(key);
        if (v == null || v.isNull()) return null;
        if (!v.isTextual()) throw new IllegalArgumentException(key + " 必须是文字");
        String t = v.asText().trim();
        return t.isEmpty() ? null : t;
    }

    private static <E extends Enum<E>> E oneOf(Class<E> type, String v, E dflt, String message) {
        if (v == null) {
            if (dflt == null) throw new IllegalArgumentException(message);
            return dflt;
        }
        try {
            return Enum.valueOf(type, v);
        } catch (IllegalArgumentException e) {
            throw new IllegalArgumentException(message);
        }
    }
}
