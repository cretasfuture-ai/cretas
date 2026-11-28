package com.cretas.aims.i18n;

import com.cretas.aims.dto.smartbi.MetricResult;

/** Fixed wording for read-only chat controls and result notices. */
public final class ChatReadMessages {
    private ChatReadMessages() {
    }

    public static String text(String key, Object... args) {
        return OutputMessages.render("chat-read", RequestLocaleContext.currentLanguage(), key, args);
    }

    public static String profitCoverageNotice(MetricResult netProfit) {
        var costOnlyPeriods = netProfit.getCostOnlyPeriods();
        if (costOnlyPeriods == null || costOnlyPeriods.isEmpty()) {
            return netProfit.getValue() == null ? text("finance.netProfitUnavailable") : null;
        }
        String months = String.join(", ", costOnlyPeriods);
        String profit = netProfit.getValue() == null
                ? text("finance.netProfitUnavailable")
                : text("finance.partialNetProfit", netProfit.getValue().toPlainString());
        return profit + " " + text("finance.costOnlyPeriods", months);
    }
}
