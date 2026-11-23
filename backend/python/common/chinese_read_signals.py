"""Chinese lookup verbs shared by query interpretation and text redaction."""

AGGREGATE_VERBS = r"统计|分析|对比|汇总"
READ_VERBS = rf"查看|查询|查一下|看看|看一下|{AGGREGATE_VERBS}"
