package com.cretas.aims.service.finance;

import com.cretas.aims.dto.finance.report.ShippedGrossProfitDTO;
import com.cretas.aims.dto.finance.report.ShippedRevenueBasis;
import com.cretas.aims.dto.smartbi.IntentResult;
import com.cretas.aims.entity.smartbi.enums.SmartBIIntent;
import com.cretas.aims.i18n.ChatReadMessages;
import com.cretas.aims.security.AuthenticatedActor;
import com.cretas.aims.security.BusinessRowScope;
import com.cretas.aims.security.InsightPriceAccess;
import com.cretas.aims.service.processsecret.ProcessSecretLlmCostScope;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.math.BigDecimal;
import java.time.LocalDate;
import java.util.List;

/** Applies the chat reader's access checks before calling the whole-factory shipment report. */
@Service
@RequiredArgsConstructor
public class ShippedGrossProfitChatQuery {
    private static final String INVALID_PERIOD = "INVALID_PERIOD";
    private final ShipmentSkuMarginService shipments;
    private final InsightPriceAccess priceAccess;
    private final BusinessRowScope rowScope;
    private final ProcessSecretLlmCostScope costScope;

    public static boolean handles(IntentResult result) {
        if (result.getIntent() != SmartBIIntent.QUERY_PROFIT_ANALYSIS || result.getParameters() == null) {
            return false;
        }
        Object metrics = result.getParameters().get("metrics");
        if (metrics instanceof List<?> recognizedMetrics) {
            return recognizedMetrics.contains("毛利") || recognizedMetrics.contains("毛利率");
        }
        return "毛利".equals(result.getParameters().get("metric"));
    }

    @Transactional(readOnly = true, timeout = 30)
    public ShippedGrossProfitDTO load(String factoryId, LocalDate start, LocalDate end) {
        if (AuthenticatedActor.fromCurrentRequest().isEmpty() || !priceAccess.currentFinance(factoryId)
                || rowScope.recordCreatorIds(factoryId) != null
                || !costScope.forCurrentCaller(factoryId).isEmpty()) {
            return null;
        }
        if (start == null || end == null || end.isBefore(start) || !end.isBefore(start.plusYears(1))) {
            return ShippedGrossProfitDTO.builder().status(INVALID_PERIOD).build();
        }
        return shipments.summarize(factoryId, start, end);
    }

    public String answer(ShippedGrossProfitDTO result) {
        if (result == null) {
            return ChatReadMessages.text("shippedProfit.hidden");
        }
        if (INVALID_PERIOD.equals(result.getStatus())) {
            return ChatReadMessages.text("shippedProfit.periodLimit");
        }
        return ChatReadMessages.text("shippedProfit.answer", result.getPeriodStart(), result.getPeriodEnd(),
                ChatReadMessages.text(result.getBasis() == ShippedRevenueBasis.NET
                        ? "shippedProfit.net" : "shippedProfit.gross"),
                amount(result.getRevenue()), amount(result.getCost()), amount(result.getGrossProfit()),
                result.getMarginRate() == null ? amount(null) : result.getMarginRate().toPlainString() + "%",
                ShippedGrossProfitDTO.OK.equals(result.getStatus())
                        ? "" : ChatReadMessages.text("shippedProfit.status." + result.getStatus()));
    }

    private static String amount(BigDecimal value) {
        return value == null ? ChatReadMessages.text("shippedProfit.unknown") : value.toPlainString();
    }
}
