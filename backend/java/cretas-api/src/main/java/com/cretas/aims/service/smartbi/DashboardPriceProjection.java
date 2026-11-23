package com.cretas.aims.service.smartbi;

import com.cretas.aims.dto.smartbi.AIInsight;
import com.cretas.aims.dto.smartbi.Alert;
import com.cretas.aims.dto.smartbi.ChartConfig;
import com.cretas.aims.dto.smartbi.DashboardResponse;
import com.cretas.aims.dto.smartbi.KPICard;
import com.cretas.aims.dto.smartbi.MetricResult;
import com.cretas.aims.dto.smartbi.NLQueryResponse;
import com.cretas.aims.dto.smartbi.UnifiedDashboardResponse;
import com.cretas.aims.dto.smartbi.chart.AdaptiveChartResponse;
import com.cretas.aims.i18n.RequestLocaleContext;
import com.cretas.aims.security.PriceFieldResponseAdvice;

import java.util.ArrayList;
import java.util.Collection;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;

/**
 * 经营驾驶舱读接口的价格裁剪 (读出时按副本裁, 不改缓存里的原对象)。
 *
 * <p>默认拒绝: 只有能认出是经营计数 / 经营比率的数留下, 认不出的一律去掉 —— 金额、目标、环比额、按金额的排名、
 * 可与总额组合的占比都不给。判不判受限由 {@code InsightPriceAccess} 决定, 本类只管裁什么。
 */
public final class DashboardPriceProjection {
    /** 名字能证明它是数量: 以计数词结尾 (discount / account 不算), 允许跟一个单位括号。 */
    private static final Pattern OPERATING_NAME = Pattern.compile(
            "(?i)^.*(?:(?<!ac)(?<!dis)counts?|quantity|qty"
                    + "|(?:yield|pass|fpy|oee|defect|qualified|scrap|on_?time|utilization)(?:_?(?:rate|ratio|pct))?"
                    + "|单数|数量|件数|人数|家数|户数|次数|天数|批数|单量|件量|门店数|账单数|客户数|网点数|产量|销量|重量|库存量"
                    + "|良率|合格率|不良率|出成率|直通率|及时率|准时率|稼动率|利用率)(?:\\s*[（(][^（()）]*[）)])?$");
    /** 在 {@link PriceFieldResponseAdvice#looksLikeMoneyKey} 之外再认的金额名称 (英 / 意列名与简称)。 */
    private static final Pattern MONEY_NAME = Pattern.compile(
            "(?i)(?:[¥￥$€£]|价|总额|销售额|采购额|订单额|应收|应付|账款|欠款|回款|货款|毛利|净利|流水|产值|货值|价值|余额|额度"
                    + "|单均|人民币|万元|千元|亿元|元(?:[/／每]|$|[）)])"
                    + "|gmv|turnover|receivable|payable|margin|(?:^|_)roi(?:_|$)|bill_?value|(?:^|_)aov(?:_|$)|balance|payment"
                    + "|spend|income|debt|(?:inventory|stock|order)_?value|total_?sales|(?:^|_)sales$|currency"
                    + "|prezz|import[oi]|ricav|fatturat|\\byuan\\b|\\b(?:cny|rmb|usd|eur)\\b)");
    private static final Set<String> COUNT_UNITS = Set.of(
            "单", "家", "个", "件", "次", "笔", "人", "天", "条", "箱", "袋", "包", "瓶", "盒", "只", "台", "份", "张", "桌", "位",
            "批", "kg", "g", "t", "吨", "千克", "公斤", "斤", "克", "升", "ml", "l");
    private static final List<String> CARD_NAMES =
            List.of("key", "title", "label", "name", "metric", "metricCode", "metricName");
    private static final Set<String> CARD_TEXT = Set.of("key", "title", "label", "name", "metric", "metricCode", "metricName",
            "value", "formattedValue", "unit", "trend", "status", "type", "formatPattern");
    private static final List<String> MEASURE_NAMES =
            List.of("yAxisField", "yaxisField", "yField", "yAxisLabel", "measure", "measureField", "valueField");
    private static final Set<String> LABEL_KEYS = Set.of(
            "name", "label", "dimension", "nextDimension", "parentDimension", "parentValue", "filterValue", "drillPath");
    private static final Pattern DATE = Pattern.compile("\\d{4}-(?:W\\d{1,2}|\\d{2}(?:-\\d{2}(?:T[0-9:.]+)?)?)");
    private static final Pattern HAS_LETTER = Pattern.compile("\\p{L}");

    private DashboardPriceProjection() {}

    static boolean namesMoney(String text) {
        return text != null && (PriceFieldResponseAdvice.looksLikeMoneyKey(text) || MONEY_NAME.matcher(text).find());
    }

    static boolean namesOperating(String text) {
        return text != null && !namesMoney(text) && OPERATING_NAME.matcher(text.trim()).matches();
    }

    private static boolean operating(String unit, List<String> names) {
        if (namesMoney(unit) || names.stream().anyMatch(DashboardPriceProjection::namesMoney)) return false;
        return names.stream().anyMatch(DashboardPriceProjection::namesOperating)
                || (unit != null && COUNT_UNITS.contains(unit.trim().toLowerCase(Locale.ROOT)));
    }

    /** 说明文字里带金额名称、金额或认不出单位的数 ⇒ 不给。 */
    private static boolean safeText(String text) {
        return text == null || !(namesMoney(text) || DashboardInsightProjection.hasUnverifiedAmount(text));
    }

    /** 整段回答因金额被收起时给的一句话 (按请求语言)。 */
    public static String hiddenNotice() {
        return switch (RequestLocaleContext.currentLanguage()) {
            case "en-US" -> "Amounts are not shown with your current permissions.";
            case "it-IT" -> "Gli importi non sono visibili con le autorizzazioni attuali.";
            default -> "当前权限下不显示金额。";
        };
    }

    // ---------------------------------------------------------------- 类型化响应

    public static DashboardResponse restrict(DashboardResponse dashboard) {
        if (dashboard == null) return null;
        return dashboard.toBuilder()
                .kpiCards(kpiCards(dashboard.getKpiCards()))
                .metricCards(metricCards(dashboard.getMetricCards()))
                // 榜单没有单位字段, 现有榜单都按金额排序, 名次本身也能推出金额高低
                .rankings(dashboard.getRankings() == null ? null : Map.of())
                .charts(charts(dashboard.getCharts()))
                .chartList(chartList(dashboard.getChartList()))
                .alerts(alerts(dashboard.getAlerts()))
                // Shared dashboard caches may still contain legacy free-form text.
                .aiInsights(DashboardInsightProjection.rules(dashboard))
                .suggestions(List.of())
                .recommendations(List.of())
                .amountsHidden(true)
                .build();
    }

    public static UnifiedDashboardResponse restrict(UnifiedDashboardResponse unified) {
        if (unified == null) return null;
        return UnifiedDashboardResponse.builder()
                .period(unified.getPeriod()).startDate(unified.getStartDate()).endDate(unified.getEndDate())
                .sales(restrict(unified.getSales())).finance(restrict(unified.getFinance()))
                .inventory(restrict(unified.getInventory())).production(restrict(unified.getProduction()))
                .quality(restrict(unified.getQuality())).procurement(restrict(unified.getProcurement()))
                .departmentRanking(unified.getDepartmentRanking() == null ? null : List.of())
                .regionRanking(unified.getRegionRanking() == null ? null : List.of())
                .alerts(alerts(unified.getAlerts()))
                .recommendations(unified.getRecommendations() == null ? null : List.of())
                .aiInsights(insights(unified.getAiInsights()))
                .generatedAt(unified.getGeneratedAt()).fromCache(unified.isFromCache())
                .cacheExpireAt(unified.getCacheExpireAt()).dataVersion(unified.getDataVersion())
                .amountsHidden(true)
                .build();
    }

    public static DynamicAnalysisService.DashboardResponse restrict(DynamicAnalysisService.DashboardResponse source) {
        if (source == null) return null;
        var view = new DynamicAnalysisService.DashboardResponse();
        view.setUploadId(source.getUploadId());
        view.setTableType(source.getTableType());
        view.setKpiCards(cardMaps(source.getKpiCards()));
        view.setCharts(source.getCharts() == null ? null
                : source.getCharts().stream().filter(DashboardPriceProjection::operatingChart).toList());
        // 洞察是自由文字 (「最高 / 合计」后跟列值), 不逐句猜, 整段不给
        view.setInsights(source.getInsights() == null ? null : List.of());
        view.setFieldDefinitions(source.getFieldDefinitions());
        view.setAmountsHidden(true);
        return view;
    }

    /** evaluation / dataFeatures 是按列算的统计和说明文字, 认不出口径, 不给。 */
    public static AdaptiveChartResponse restrict(AdaptiveChartResponse source) {
        if (source == null) return null;
        return AdaptiveChartResponse.builder()
                .charts(source.getCharts() == null ? null : source.getCharts().stream()
                        .filter(chart -> chart != null && safeText(chart.getPurpose())
                                && operatingChart(chart.getEchartsOption()))
                        .toList())
                .build();
    }

    public static NLQueryResponse restrict(NLQueryResponse source) {
        if (source == null) return null;
        String hiddenNotice = hiddenNotice();
        return NLQueryResponse.builder()
                .intent(source.getIntent()).intentCode(source.getIntentCode()).confidence(source.getConfidence())
                .toolName(source.getToolName()).skillName(source.getSkillName())
                .responseText(safeText(source.getResponseText()) ? source.getResponseText() : hiddenNotice)
                .parameters(source.getParameters())
                .chartConfig(operatingChart(source.getChartConfig()) ? source.getChartConfig() : null)
                .charts(chartList(source.getCharts()))
                .suggestions(source.getSuggestions()).followUpQuestions(source.getFollowUpQuestions())
                .followUpChips(source.getFollowUpChips())
                .needsClarification(source.isNeedsClarification())
                .clarificationQuestion(source.getClarificationQuestion())
                .message(safeText(source.getMessage()) ? source.getMessage() : hiddenNotice)
                .build();
    }

    private static List<KPICard> kpiCards(List<KPICard> cards) {
        if (cards == null) return null;
        return cards.stream()
                .filter(card -> card != null && operating(card.getUnit(), names(card.getKey(), card.getTitle())))
                .map(card -> KPICard.builder()
                        .key(card.getKey()).title(card.getTitle()).value(card.getValue()).rawValue(card.getRawValue())
                        .unit(card.getUnit()).change(card.getChange()).changeRate(card.getChangeRate())
                        .trend(card.getTrend()).status(card.getStatus())
                        .compareText(safeText(card.getCompareText()) ? card.getCompareText() : null)
                        .description(safeText(card.getDescription()) ? card.getDescription() : null)
                        .targetValue(card.getTargetValue()).completionRate(card.getCompletionRate())
                        .build())
                .toList();
    }

    private static List<MetricResult> metricCards(List<MetricResult> cards) {
        if (cards == null) return null;
        return cards.stream()
                .filter(card -> card != null && safeText(card.getDescription())
                        && operating(card.getUnit(), names(card.getMetricCode(), card.getMetricName())))
                .toList();
    }

    private static List<String> names(String... names) {
        return java.util.Arrays.stream(names).filter(java.util.Objects::nonNull).toList();
    }

    private static Map<String, ChartConfig> charts(Map<String, ChartConfig> charts) {
        if (charts == null) return null;
        var kept = new LinkedHashMap<String, ChartConfig>();
        charts.forEach((key, chart) -> {
            if (!namesMoney(key) && operatingChart(chart)) kept.put(key, chart);
        });
        return kept;
    }

    private static List<ChartConfig> chartList(List<ChartConfig> charts) {
        return charts == null ? null : charts.stream().filter(DashboardPriceProjection::operatingChart).toList();
    }

    /** 明确画的是计数、没有按列名展开的系列、且标题 / 行键 / 选项都没有金额名称的图才留。 */
    private static boolean operatingChart(ChartConfig chart) {
        return chart != null && chart.getSeriesField() == null && namesOperating(chart.getYAxisField())
                && !namesMoney(chart.getTitle()) && onlyAxes(chart) && freeOfMoney(chart.getOptions());
    }

    private static boolean onlyAxes(ChartConfig chart) {
        return chart.getData() == null || chart.getData().stream().allMatch(row -> row.entrySet().stream()
                .allMatch(cell -> cell.getKey().equals(chart.getYAxisField()) || !(cell.getValue() instanceof Number))
                && freeOfMoney(row));
    }

    private static List<Alert> alerts(List<Alert> alerts) {
        if (alerts == null) return null;
        return alerts.stream()
                .filter(alert -> alert != null && namesOperating(alert.getMetric()) && safeText(alert.getTitle())
                        && safeText(alert.getMessage()) && safeText(alert.getSuggestion()))
                .toList();
    }

    private static List<AIInsight> insights(List<AIInsight> insights) {
        return insights == null ? null : insights.stream()
                .filter(insight -> insight != null && safeText(insight.getMessage()) && safeText(insight.getCategory())
                        && safeText(insight.getActionSuggestion()) && safeText(insight.getRelatedEntity()))
                .toList();
    }

    // ---------------------------------------------------------------- Map / List 响应 (动态分析、下钻)

    public static List<Map<String, Object>> cardMaps(List<Map<String, Object>> cards) {
        return cards == null ? null : cards.stream().filter(DashboardPriceProjection::operatingCard)
                .map(DashboardPriceProjection::cardView).toList();
    }

    /** 留下的计数卡去掉说明文字里的金额; 数值与名称照给。 */
    private static Map<String, Object> cardView(Map<?, ?> card) {
        var view = new LinkedHashMap<String, Object>();
        card.forEach((key, value) -> {
            if (!(value instanceof String text) || CARD_TEXT.contains(String.valueOf(key)) || safeText(text)) {
                view.put(String.valueOf(key), value);
            }
        });
        return view;
    }

    private static boolean operatingCard(Map<?, ?> card) {
        if (card == null) return false;
        return operating(text(card.get("unit")), texts(card, CARD_NAMES))
                && !namesMoney(text(card.get("formatPattern"))) && !namesMoney(text(card.get("type")));
    }

    private static boolean operatingChart(Map<?, ?> chart) {
        if (chart == null || !freeOfMoney(chart)) return false;
        var measures = new ArrayList<>(texts(chart, MEASURE_NAMES));
        if (chart.get("yAxis") instanceof Map<?, ?> axis) measures.addAll(texts(axis, List.of("name")));
        if (chart.get("series") instanceof Collection<?> series) {
            for (Object item : series) {
                String name = item instanceof Map<?, ?> map ? text(map.get("name")) : null;
                if (name == null) return false;
                measures.add(name);
            }
        }
        return !measures.isEmpty() && measures.stream().allMatch(DashboardPriceProjection::namesOperating);
    }

    private static String text(Object value) {
        return value instanceof String text ? text : null;
    }

    private static List<String> texts(Map<?, ?> map, List<String> keys) {
        return keys.stream().map(map::get).filter(String.class::isInstance).map(String.class::cast).toList();
    }

    private static boolean freeOfMoney(Object node) {
        if (node instanceof Map<?, ?> map) {
            return map.entrySet().stream()
                    .allMatch(entry -> !namesMoney(String.valueOf(entry.getKey())) && freeOfMoney(entry.getValue()));
        }
        if (node instanceof Collection<?> list) return list.stream().allMatch(DashboardPriceProjection::freeOfMoney);
        return !(node instanceof String text) || !namesMoney(text);
    }

    /** 任意 JSON 形状 (先转成 Map / List): 数字只留名字能证明是计数的, 榜单 / 图表清空, 文字带金额就去掉。 */
    public static Map<String, Object> restrictTree(Map<?, ?> source) {
        var view = new LinkedHashMap<String, Object>();
        source.forEach((key, value) -> view.put(String.valueOf(key), restrictNode(String.valueOf(key), value)));
        return view;
    }

    private static Object restrictNode(String key, Object node) {
        String name = key.toLowerCase(Locale.ROOT);
        boolean ordered = name.contains("rank") || name.startsWith("top") || name.contains("chart");
        if (node instanceof Map<?, ?> map) return ordered ? Map.of() : restrictTree(map);
        if (node instanceof Collection<?> list) {
            var view = new ArrayList<>();
            // 带名次的行按金额排序, 只清数值会留下高低顺序
            boolean ranked = list.stream().anyMatch(item -> item instanceof Map<?, ?> map && map.containsKey("rank"));
            if (ordered || ranked) return view;
            for (Object item : list) {
                if (item instanceof Map<?, ?> map && map.containsKey("rawValue")) {
                    if (operatingCard(map)) view.add(cardView(map));
                } else {
                    Object kept = item instanceof Number ? null : restrictNode(key, item);
                    if (kept != null) view.add(kept);
                }
            }
            return view;
        }
        if (node instanceof Number) return namesOperating(key) || "level".equals(key) ? node : null;
        if (node instanceof String text) {
            boolean keep = DATE.matcher(text).matches()
                    || (LABEL_KEYS.contains(key) ? HAS_LETTER.matcher(text).find() && !namesMoney(text) : safeText(text));
            return keep ? text : null;
        }
        return node;
    }
}
