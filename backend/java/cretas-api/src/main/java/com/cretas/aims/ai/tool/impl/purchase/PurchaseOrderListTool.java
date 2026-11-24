package com.cretas.aims.ai.tool.impl.purchase;

import com.cretas.aims.ai.tool.AbstractBusinessTool;
import com.cretas.aims.ai.tool.FinanceReviewStatusGuard;
import com.cretas.aims.ai.tool.StatusFilter;
import com.cretas.aims.ai.tool.TimeRangeFilter;
import com.cretas.aims.dto.common.PageResponse;
import com.cretas.aims.entity.enums.PurchaseOrderStatus;
import com.cretas.aims.entity.inventory.PurchaseOrder;
import com.cretas.aims.security.BusinessRowScope;
import com.cretas.aims.security.PriceSensitive;
import com.cretas.aims.security.PriceSensitiveContext;
import com.cretas.aims.service.impl.PermissionServiceImpl;
import com.fasterxml.jackson.core.type.TypeReference;
import com.cretas.aims.service.inventory.PurchaseService;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Component;

import java.time.LocalDate;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

@Slf4j
@Component
public class PurchaseOrderListTool extends AbstractBusinessTool {

    @Autowired
    private PurchaseService purchaseService;

    @Autowired
    private BusinessRowScope rowScope;

    @Override
    public String getToolName() {
        return "purchase_order_list";
    }

    @Override
    public String getDescription() {
        return "列出本厂向供应商下的采购订单，或查询采购订单单数（筛选后总数）。"
                + "可按下单日期 orderDate（含首尾日）和状态筛选，按下单日期倒序分页。"
                + "期间下单金额使用采购订单期间汇总。";
    }

    @Override
    public Map<String, Object> getParametersSchema() {
        Map<String, Object> schema = new HashMap<>();
        schema.put("type", "object");

        Map<String, Object> properties = new HashMap<>();

        // 状态取自枚举本身: 以前手写的列表里有枚举不存在的值 (valueOf 必炸), 又漏了真实状态
        Map<String, Object> status = StatusFilter.property("采购订单状态筛选",
                StatusFilter.wordsOf(PurchaseOrderStatus.class, PurchaseOrderStatus::getDisplayName, Map.of(
                        PurchaseOrderStatus.SUBMITTED, List.of("待审批"),
                        PurchaseOrderStatus.APPROVED, List.of("已批准", "审批通过"),
                        PurchaseOrderStatus.PARTIAL_RECEIVED, List.of("收货中", "到货中"))));
        properties.put("status", status);
        properties.put("startDate", TimeRangeFilter.dateProperty("下单日期开始（含）"));
        properties.put("endDate", TimeRangeFilter.dateProperty("下单日期结束（含）"));

        Map<String, Object> page = new HashMap<>();
        page.put("type", "integer");
        page.put("description", "页码，从1开始");
        page.put("default", 1);
        page.put("minimum", 1);
        properties.put("page", page);

        Map<String, Object> size = new HashMap<>();
        size.put("type", "integer");
        size.put("description", "每页记录数");
        size.put("default", 10);
        properties.put("size", size);

        schema.put("properties", properties);
        schema.put("required", Collections.emptyList());
        return schema;
    }

    @Override
    protected List<String> getRequiredParameters() {
        return Collections.emptyList();
    }

    @Override
    protected Map<String, Object> doExecute(String factoryId, Map<String, Object> params, Map<String, Object> context) throws Exception {
        Integer page = getInteger(params, "page", 1);
        Integer size = getInteger(params, "size", 10);
        String statusStr = getString(params, "status");

        var access = rowScope.recordAccessForExecution(factoryId, getUserId(context), getUserRole(context));
        // 与采购台账一样按当前在册角色拦截待财审，覆盖显式状态和普通列表。
        FinanceReviewStatusGuard.check(statusStr, access.role(), "采购单");
        PurchaseOrderStatus status = statusStr == null || statusStr.isBlank()
                ? null : PurchaseOrderStatus.valueOf(statusStr);
        LocalDate from = TimeRangeFilter.parseDate(params.get("startDate"), "startDate");
        LocalDate to = TimeRangeFilter.parseDate(params.get("endDate"), "endDate");
        PageResponse<PurchaseOrder> result = purchaseService.searchPurchaseOrdersForChat(factoryId, status, from, to,
                access.creatorIds(), !PermissionServiceImpl.canViewFinanceReview(access.role()), page, size);
        List<?> rows = result.getContent() != null ? result.getContent() : List.of();
        if (!rows.isEmpty() && (!access.factoryUser() || !replyShowsPriceSpec(context, PriceSensitive.PURCHASE))) {
            // MCP can invoke this executor directly. Apply the same Jackson annotations before rows leave the tool.
            try (var ignored = PriceSensitiveContext.scoped(true)) {
                rows = objectMapper.convertValue(rows, new TypeReference<List<Map<String, Object>>>() {});
            }
        }
        Map<String, Object> data = buildPageResult(rows, result);
        if (from != null && to != null) {
            data.put(TimeRangeFilter.APPLIED, Map.of("from", from.toString(), "to", to.toString()));
        }
        return data;
    }

    /** spec §8.2 只读查询, 无副作用 */
    @Override
    public AccessMode getAccessMode() {
        return AccessMode.READ;
    }

    /**
     * S6 gated-data rule (2026-10-29): the AI / Skill path admits exactly who the direct API admits
     * for the same data; pinned by GatedDataToolAiPathPermissionTest.
     */
    @Override
    public Set<String> getRequiredPermissions() {
        return Set.of("procurement:read", "procurement:read_write");
    }
}
