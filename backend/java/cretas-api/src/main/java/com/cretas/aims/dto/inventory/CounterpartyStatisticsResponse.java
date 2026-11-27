package com.cretas.aims.dto.inventory;

import com.cretas.aims.security.PriceSensitive;
import com.cretas.aims.service.inventory.TradeCaliberSettings;
import com.cretas.aims.service.report.ArApReportProjection;
import com.fasterxml.jackson.annotation.JsonInclude;

import java.math.BigDecimal;
import java.util.Map;

/** HTTP serialization of counterparty statistics after the ledger amount projection. */
public final class CounterpartyStatisticsResponse {
    private CounterpartyStatisticsResponse() {
    }

    public record Customer(
            String customerId, String customerName, String type, String industry, Integer rating,
            @JsonInclude(JsonInclude.Include.NON_NULL) BigDecimal creditLimit,
            @JsonInclude(JsonInclude.Include.NON_NULL) BigDecimal currentBalance,
            @JsonInclude(JsonInclude.Include.NON_NULL) BigDecimal creditAvailable,
            Boolean isActive, Long committedOrderCount,
            @PriceSensitive BigDecimal contractAmount,
            @PriceSensitive BigDecimal averageOrderValue,
            String lastOrderDate,
            @PriceSensitive BigDecimal pendingShipmentAmount,
            @PriceSensitive BigDecimal pendingInvoiceAmount,
            @JsonInclude(JsonInclude.Include.NON_NULL) BigDecimal pendingCollection,
            @JsonInclude(JsonInclude.Include.NON_NULL) BigDecimal receivedAmount,
            Long totalOrders,
            @PriceSensitive BigDecimal totalSales, TradeCaliberSettings.LedgerMode counterpartyLedgerScopeMode,
            @JsonInclude(JsonInclude.Include.NON_NULL) String arApAmountNotice) {

        public static Customer from(Map<String, Object> statistics) {
            return new Customer((String) statistics.get("customerId"), (String) statistics.get("customerName"),
                    (String) statistics.get("type"), (String) statistics.get("industry"),
                    (Integer) statistics.get("rating"), (BigDecimal) statistics.get("creditLimit"),
                    (BigDecimal) statistics.get("currentBalance"), (BigDecimal) statistics.get("creditAvailable"),
                    (Boolean) statistics.get("isActive"), (Long) statistics.get("committedOrderCount"),
                    (BigDecimal) statistics.get("contractAmount"), (BigDecimal) statistics.get("averageOrderValue"),
                    (String) statistics.get("lastOrderDate"), (BigDecimal) statistics.get("pendingShipmentAmount"),
                    (BigDecimal) statistics.get("pendingInvoiceAmount"), (BigDecimal) statistics.get("pendingCollection"),
                    (BigDecimal) statistics.get("receivedAmount"), (Long) statistics.get("totalOrders"),
                    (BigDecimal) statistics.get("totalSales"),
                    (TradeCaliberSettings.LedgerMode) statistics.get(TradeCaliberSettings.LEDGER_KEY),
                    (String) statistics.get(ArApReportProjection.NOTICE));
        }
    }

    public record Supplier(
            String supplierId, String supplierName, Integer rating, Boolean isActive, Long committedOrderCount,
            @JsonInclude(JsonInclude.Include.NON_NULL) BigDecimal creditLimit,
            @JsonInclude(JsonInclude.Include.NON_NULL) BigDecimal currentBalance,
            @PriceSensitive(permission = PriceSensitive.PURCHASE) BigDecimal purchaseAmount,
            @PriceSensitive(permission = PriceSensitive.PURCHASE) BigDecimal pendingReceiptAmount,
            @PriceSensitive(permission = PriceSensitive.PURCHASE) BigDecimal pendingInvoiceAmount,
            @JsonInclude(JsonInclude.Include.NON_NULL) BigDecimal pendingPayable,
            @JsonInclude(JsonInclude.Include.NON_NULL) BigDecimal paidAmount,
            Long totalOrders,
            @PriceSensitive(permission = PriceSensitive.PURCHASE) BigDecimal totalAmount,
            Number averageDeliveryDays, Number onTimeDeliveryRate,
            TradeCaliberSettings.LedgerMode counterpartyLedgerScopeMode,
            @JsonInclude(JsonInclude.Include.NON_NULL) String arApAmountNotice) {

        public static Supplier from(Map<String, Object> statistics) {
            return new Supplier((String) statistics.get("supplierId"), (String) statistics.get("supplierName"),
                    (Integer) statistics.get("rating"), (Boolean) statistics.get("isActive"),
                    (Long) statistics.get("committedOrderCount"), (BigDecimal) statistics.get("creditLimit"),
                    (BigDecimal) statistics.get("currentBalance"), (BigDecimal) statistics.get("purchaseAmount"),
                    (BigDecimal) statistics.get("pendingReceiptAmount"), (BigDecimal) statistics.get("pendingInvoiceAmount"),
                    (BigDecimal) statistics.get("pendingPayable"), (BigDecimal) statistics.get("paidAmount"),
                    (Long) statistics.get("totalOrders"), (BigDecimal) statistics.get("totalAmount"),
                    (Number) statistics.get("averageDeliveryDays"), (Number) statistics.get("onTimeDeliveryRate"),
                    (TradeCaliberSettings.LedgerMode) statistics.get(TradeCaliberSettings.LEDGER_KEY),
                    (String) statistics.get(ArApReportProjection.NOTICE));
        }
    }
}
