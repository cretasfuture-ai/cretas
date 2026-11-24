"""User-facing copy for deterministic projections, keyed by plan vocabulary."""
WORDS = {
    "en-US": {
        "sum": "Total", "mean": "Average", "max": "Maximum", "min": "Minimum", "count": "Count",
        "nunique": "Distinct count", "ratio": "Ratio", "day": "day", "week": "week", "month": "month",
        "row": "row", "share": "Share", "den": "Denominator", "how": "Calculation",
        "scope": "{n} detail rows", "none": "No value", "whole": "All matching detail rows",
        "per": "{agg} per {grain}", "no_threshold": "The table provides no threshold for this judgment.",
        "all_rows": "all detail rows", "same_filters": "same filters", "parent_group": "parent group",
    },
    "zh-CN": {
        "sum": "合计", "mean": "平均", "max": "最高", "min": "最低", "count": "计数", "nunique": "去重计数",
        "ratio": "比率", "day": "日", "week": "周", "month": "月", "row": "行", "share": "占比",
        "den": "分母", "how": "计算口径", "scope": "纳入 {n} 条明细", "none": "无有效值", "whole": "全部匹配明细",
        "per": "按{grain}{agg}", "no_threshold": "表内没有阈值，无法判断是否异常。",
        "all_rows": "全表明细", "same_filters": "同筛选范围", "parent_group": "上级分组",
    },
    "it-IT": {
        "sum": "Totale", "mean": "Media", "max": "Massimo", "min": "Minimo", "count": "Conteggio",
        "nunique": "Conteggio distinto", "ratio": "Rapporto", "day": "giorno", "week": "settimana",
        "month": "mese", "row": "riga", "share": "Quota", "den": "Denominatore", "how": "Calcolo",
        "scope": "{n} righe di dettaglio", "none": "Nessun valore", "whole": "Tutte le righe corrispondenti",
        "per": "{agg} per {grain}", "no_threshold": "La tabella non fornisce una soglia per questo giudizio.",
        "all_rows": "tutte le righe", "same_filters": "stessi filtri", "parent_group": "gruppo superiore",
    },
}
