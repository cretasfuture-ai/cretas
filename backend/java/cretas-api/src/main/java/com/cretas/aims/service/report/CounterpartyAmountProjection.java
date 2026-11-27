package com.cretas.aims.service.report;

import com.cretas.aims.security.ArApAmountAccess;
import com.cretas.aims.security.PriceSensitiveContext;

import java.util.HashMap;
import java.util.Map;
import java.util.Set;

/** Applies the shared ledger gate to counterparty amounts stored as whole-factory snapshots. */
public final class CounterpartyAmountProjection {
    private static final Set<String> CUSTOMER = Set.of(
            "creditLimit", "currentBalance", "creditAvailable", "pendingCollection", "receivedAmount");
    private static final Set<String> SUPPLIER = Set.of(
            "creditLimit", "currentBalance", "pendingPayable", "paidAmount");
    private static final Set<String> OVERALL = Set.of("totalOutstandingBalance", "totalCreditLimit");

    private CounterpartyAmountProjection() {}

    public static boolean visible(ArApAmountAccess access, String factoryId) {
        // These snapshots cannot be split by ledger owner.
        return ArApAmountAccess.currentOrDenied(access, factoryId).wholeFactory();
    }

    public static Map<String, Object> customer(Map<String, Object> data, boolean visible) {
        return project(data, visible, CUSTOMER);
    }

    public static Map<String, Object> supplier(Map<String, Object> data, boolean visible) {
        return project(data, visible, SUPPLIER);
    }

    public static Map<String, Object> overall(Map<String, Object> data, boolean visible) {
        return project(data, visible, OVERALL);
    }

    private static Map<String, Object> project(Map<String, Object> data, boolean visible, Set<String> amounts) {
        if (visible) {
            // Preserve these already-authorized amounts through generic map masking.
            PriceSensitiveContext.approveKeys(data, amounts);
            PriceSensitiveContext.recordVisibleKeys(amounts);
            return data;
        }
        Map<String, Object> projected = new HashMap<>(data);
        amounts.forEach(projected::remove);
        projected.put(ArApReportProjection.NOTICE, ArApAmountAccess.deniedMessage());
        return projected;
    }
}
