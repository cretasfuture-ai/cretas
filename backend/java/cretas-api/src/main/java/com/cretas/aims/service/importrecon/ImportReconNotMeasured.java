package com.cretas.aims.service.importrecon;

import java.util.ArrayList;
import java.util.EnumMap;
import java.util.List;
import java.util.Map;

/**
 * 一次运行里「没核」的东西, 按类合并: 每类一条, 带计数与最多 3 个例子。只要有一条, 运行就不是 MEASURED。
 * 枚举的声明顺序就是展示顺序: 整体性的真原因 (没配置 / 超限 / 没读到) 排在前面, 明细类排后面, 不会被挤掉。
 */
public final class ImportReconNotMeasured {

    /** reason 是中文兜底; 界面按 code 取当前语言的词条。 */
    public enum Code {
        FAILED("对账出错，没核成"),
        STALE("对账执行超时，没核成"),
        NO_PROFILE("没有配置要核对的来源"),
        NO_CATALOG("本厂产品库里没有产品编码"),
        TRIGGER_MISSING("触发对账的上传已删除、未完成或早于 180 天"),
        TRUNCATED("上传表太多，没核的较早的表"),
        BUDGET("总行数超出一次对账的上限，没核的表"),
        TOO_LARGE("单张表行数太多，没核的表"),
        HEADER_UNMATCHED("上传的表头不是已配置的来源"),
        NOT_INDEPENDENT("来源标为不独立（由系统数据整理），不互比"),
        NO_COUNTERPART("没有可比的另一份来源"),
        CODE_HIT_LOW("配置的编码列与产品库对不上（命中低于 80%）的表"),
        SHEET_NO_DATE("表名不是单独一个完整日期的表"),
        ONE_SIDED_DATE("只有一份来源写了的日期"),
        DUP_SOURCE("同一来源有两份文件都写了同一天同一产品，不知以哪份为准"),
        ROW_BAD_DATE("日期认不出的行"),
        ROW_UNKNOWN_CODE("产品编码不在产品库（或产品库里有重复编码）的行"),
        ROW_SKIPPED("按配置排除的小计或合计行"),
        UNIT("数量格为空，或单位对不上又没有箱规可换算的产品"),
        NOTHING_COMPARED("没有两份来源同时覆盖的日期");

        final String reason;

        Code(String reason) {
            this.reason = reason;
        }
    }

    public record Item(Code code, String reason, int count, List<String> examples) {
        static Item of(Code code) {
            return new Item(code, code.reason, 1, List.of());
        }
    }

    static final int MAX_EXAMPLES = 3;
    private static final int MAX_EXAMPLE_LENGTH = 120;

    private final Map<Code, Integer> counts = new EnumMap<>(Code.class);
    private final Map<Code, List<String>> examples = new EnumMap<>(Code.class);

    public void add(Code code, String example) {
        add(code, 1, example == null ? List.of() : List.of(example));
    }

    void add(Code code, int count, List<String> newExamples) {
        counts.merge(code, count, Integer::sum);
        List<String> ex = examples.computeIfAbsent(code, c -> new ArrayList<>());
        for (String raw : newExamples) {
            if (ex.size() >= MAX_EXAMPLES) return;
            String e = raw.length() > MAX_EXAMPLE_LENGTH ? raw.substring(0, MAX_EXAMPLE_LENGTH) : raw;
            if (!e.isBlank() && !ex.contains(e)) ex.add(e);
        }
    }

    void addAll(ImportReconNotMeasured other) {
        other.counts.forEach((c, n) -> add(c, n, other.examples.get(c)));
    }

    public boolean isEmpty() {
        return counts.isEmpty();
    }

    public List<Item> items() {
        List<Item> out = new ArrayList<>();
        counts.forEach((c, n) -> out.add(new Item(c, c.reason, n, List.copyOf(examples.get(c)))));
        return out;
    }
}
