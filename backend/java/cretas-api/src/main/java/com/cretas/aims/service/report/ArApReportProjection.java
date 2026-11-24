package com.cretas.aims.service.report;

import com.cretas.aims.ai.tool.TimeRangeFilter;
import com.cretas.aims.i18n.ErrorMessages;
import com.cretas.aims.repository.UserRepository;
import com.cretas.aims.security.AuthenticatedActor;
import com.cretas.aims.security.PriceVisibility;
import com.cretas.aims.service.finance.ArApService;
import lombok.extern.slf4j.Slf4j;
import org.springframework.context.annotation.Lazy;
import org.springframework.stereotype.Component;

import java.util.List;
import java.util.Map;

/** Projects the AR/AP ledger into an operating report before formatting, caching or export. */
@Slf4j
@Component
public class ArApReportProjection {
    public static final String NOTICE = "arApAmountNotice";
    private static final String NO_LEDGER_NOTE = "本厂尚未生成挂账单据（应收按已发货/已确认未收款挂账，应付按已入库/已确认未付款挂账）";

    private final PriceVisibility priceVisibility;
    private final UserRepository users;
    private final ArApService ledger;

    public ArApReportProjection(PriceVisibility priceVisibility, UserRepository users, @Lazy ArApService ledger) {
        this.priceVisibility = priceVisibility;
        this.users = users;
        this.ledger = ledger;
    }

    public void appendTo(Map<String, Object> report, String factoryId) {
        if (!canView(factoryId)) {
            report.put(NOTICE, ErrorMessages.text("finance.arApAmount.denied"));
            return;
        }
        Map<String, Object> overview = ledger.getFinanceRecordOverview(factoryId);
        report.put("accountsReceivable", overview.get("totalReceivable"));
        report.put("accountsPayable", overview.get("totalPayable"));
        report.put("customerPrepayments", overview.get("customerPrepayments"));
        report.put("supplierPrepayments", overview.get("supplierPrepayments"));
        report.put("arApLedgerEntryCount", overview.get("ledgerEntryCount"));
        report.put("hasArApLedgerEntries", overview.get("hasLedgerEntries"));
        if (Boolean.TRUE.equals(overview.get("scopeApplied"))) report.put("arApScopeApplied", true);
        if (Boolean.FALSE.equals(overview.get("hasLedgerEntries"))) report.put("arApNote", NO_LEDGER_NOTE);
    }

    /** The four finance tools wrap the same report under either data or financeData. */
    public static String noticeInToolResult(Object result) {
        if (!(TimeRangeFilter.toolResultOf(result) instanceof Map<?, ?> data)) return null;
        for (String key : List.of("data", "financeData")) {
            if (data.get(key) instanceof Map<?, ?> report && report.get(NOTICE) instanceof String notice) {
                return notice;
            }
        }
        return null;
    }

    private boolean canView(String factoryId) {
        var actor = AuthenticatedActor.fromCurrentExecution().orElse(null);
        if (actor == null) return false;
        if (actor.isPlatformAdmin()) return actor.hasFactoryBypass();
        if (!factoryId.equals(actor.factoryId())) return false;
        try {
            return users.findById(actor.id())
                    .filter(user -> Boolean.TRUE.equals(user.getIsActive()) && factoryId.equals(user.getFactoryId()))
                    .filter(priceVisibility::canViewArApAmounts)
                    .isPresent();
        } catch (RuntimeException error) {
            log.warn("Could not resolve AR/AP amount permissions for factory {}", factoryId, error);
            return false;
        }
    }
}
