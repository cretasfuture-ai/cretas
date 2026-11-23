package com.cretas.aims.service.quality;

import com.cretas.aims.dto.quality.FactoryRecallDTO.FinishedBatchTrace;
import com.cretas.aims.dto.quality.FactoryRecallDTO.MatchBasis;
import com.cretas.aims.dto.quality.FactoryRecallDTO.MatchStatus;
import com.cretas.aims.dto.quality.FactoryRecallDTO.TraceMatch;
import com.cretas.aims.dto.quality.FactoryRecallDTO.TraceShipment;
import com.cretas.aims.entity.ProductionBatch;
import com.cretas.aims.entity.enums.SalesDeliveryStatus;
import com.cretas.aims.entity.inventory.FinishedGoodsBatch;
import com.cretas.aims.entity.inventory.SalesDeliveryItem;
import com.cretas.aims.entity.inventory.SalesDeliveryRecord;
import com.cretas.aims.entity.lineage.BatchLineageEdge;
import com.cretas.aims.entity.sales.SalesDeliveryItemBatchAllocation;
import com.cretas.aims.repository.ProductionBatchRepository;
import com.cretas.aims.repository.inventory.FinishedGoodsBatchRepository;
import com.cretas.aims.repository.inventory.SalesDeliveryItemRepository;
import com.cretas.aims.repository.lineage.BatchLineageEdgeRepository;
import com.cretas.aims.repository.sales.SalesDeliveryItemBatchAllocationRepository;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Component;

import java.math.BigDecimal;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.stream.Collectors;

import static com.cretas.aims.service.lineage.LineageEdgeRecorder.EDGE_PRODUCTION_TO_FINISHED;
import static com.cretas.aims.service.lineage.LineageEdgeRecorder.NODE_FINISHED_BATCH;
import static com.cretas.aims.service.lineage.LineageEdgeRecorder.NODE_PRODUCTION_BATCH;

/** Read-side evidence only. Recall writes use their existing strict batch and shipment checks. */
@Component
@RequiredArgsConstructor
class FactoryRecallTraceReader {
    private static final List<SalesDeliveryStatus> SHIPPED =
            List.of(SalesDeliveryStatus.SHIPPED, SalesDeliveryStatus.DELIVERED);

    private final ProductionBatchRepository productionBatches;
    private final FinishedGoodsBatchRepository finishedBatches;
    private final BatchLineageEdgeRepository lineage;
    private final SalesDeliveryItemBatchAllocationRepository allocations;
    private final SalesDeliveryItemRepository deliveryItems;

    /**
     * Direct lineage wins. Without a direct producer, an exact number must agree with the
     * SKU and any recorded plan. A plan fallback requires a sole formal producer for that SKU.
     * Multiple possible producers are shown as candidates, and multiple proven outputs are all kept.
     */
    TraceMatch read(String factoryId, ProductionBatch batch, boolean includeShipments) {
        if (batch == null) {
            return new TraceMatch(MatchStatus.UNMATCHED, "没查到召回关联的生产批次", List.of(), null, null);
        }
        String batchId = batch.getId().toString();
        String planId = batch.getProductionPlanId();
        Set<String> linkedIds = lineage.findByFactoryIdAndSourceIdAndSourceType(
                        factoryId, batchId, NODE_PRODUCTION_BATCH).stream()
                .filter(edge -> productionEdge(factoryId, edge))
                .map(BatchLineageEdge::getTargetId).collect(Collectors.toSet());
        Map<String, FinishedGoodsBatch> goods = new LinkedHashMap<>();
        if (!linkedIds.isEmpty()) {
            finishedBatches.findByFactoryIdAndIdIn(factoryId, linkedIds)
                    .forEach(fg -> goods.put(fg.getId(), fg));
        }
        finishedBatches.findByFactoryIdAndBatchNumber(factoryId, batch.getBatchNumber())
                .ifPresent(fg -> goods.put(fg.getId(), fg));
        boolean uniquePlanSku = false;
        if (hasText(planId)) {
            finishedBatches.findByFactoryIdAndProductionPlanIdAndDeletedAtIsNull(factoryId, planId).stream()
                    .filter(fg -> sameSku(batch, fg)).forEach(fg -> goods.put(fg.getId(), fg));
            List<Long> producerIds = productionBatches.findByFactoryIdAndProductionPlanId(factoryId, planId).stream()
                    .filter(producer -> Objects.equals(batch.getProductTypeId(), producer.getProductTypeId()))
                    .map(ProductionBatch::getId).toList();
            uniquePlanSku = producerIds.equals(List.of(batch.getId()));
        }
        goods.values().removeIf(fg -> !factoryId.equals(fg.getFactoryId()) || fg.getReturnOrderItemId() != null);
        boolean unavailableTarget = !goods.keySet().containsAll(linkedIds);
        Map<String, Set<String>> producers = goods.isEmpty() ? Map.of() :
                lineage.findByFactoryIdAndTargetIdIn(factoryId, goods.keySet()).stream()
                        .filter(edge -> productionEdge(factoryId, edge))
                        .collect(Collectors.groupingBy(BatchLineageEdge::getTargetId,
                                Collectors.mapping(BatchLineageEdge::getSourceId, Collectors.toSet())));
        List<FinishedBatchTrace> rows = new ArrayList<>();
        for (FinishedGoodsBatch fg : goods.values()) {
            Set<String> owners = producers.getOrDefault(fg.getId(), Set.of());
            boolean exact = sameSku(batch, fg) && batch.getBatchNumber().equals(fg.getBatchNumber());
            boolean planAgrees = !hasText(planId) || !hasText(fg.getProductionPlanId())
                    || planId.equals(fg.getProductionPlanId());
            if (owners.contains(batchId)) {
                if (owners.size() == 1 && planAgrees) {
                    rows.add(matched(factoryId, fg, MatchBasis.LINEAGE, includeShipments));
                } else {
                    rows.add(candidate(fg, "生产血缘存在多个来源或与生产计划不一致"));
                }
            } else if (!owners.isEmpty()) {
                if (exact) rows.add(candidate(fg, "批号相同，但血缘指向其他生产批次"));
            } else if (exact && planAgrees) {
                rows.add(matched(factoryId, fg, MatchBasis.BATCH_NUMBER, includeShipments));
            } else if (hasText(planId) && planId.equals(fg.getProductionPlanId()) && sameSku(batch, fg)) {
                rows.add(uniquePlanSku ? matched(factoryId, fg, MatchBasis.UNIQUE_PLAN, includeShipments)
                        : candidate(fg, "同计划同 SKU 无法唯一定位生产批次"));
            }
        }
        rows.sort(Comparator.comparing(FinishedBatchTrace::batchNumber).thenComparing(FinishedBatchTrace::id));
        return summarize(rows, unavailableTarget);
    }

    private boolean productionEdge(String factoryId, BatchLineageEdge edge) {
        return factoryId.equals(edge.getFactoryId()) && edge.getDeletedAt() == null
                && EDGE_PRODUCTION_TO_FINISHED.equals(edge.getEdgeType())
                && NODE_PRODUCTION_BATCH.equals(edge.getSourceType())
                && NODE_FINISHED_BATCH.equals(edge.getTargetType());
    }

    private boolean sameSku(ProductionBatch batch, FinishedGoodsBatch fg) {
        return hasText(batch.getProductTypeId()) && batch.getProductTypeId().equals(fg.getProductTypeId());
    }

    private FinishedBatchTrace matched(String factoryId, FinishedGoodsBatch fg, MatchBasis basis,
                                       boolean includeShipments) {
        BigDecimal remaining = fg.getProducedQuantity() == null || fg.getShippedQuantity() == null ? null
                : fg.getProducedQuantity().subtract(fg.getShippedQuantity());
        return new FinishedBatchTrace(fg.getId(), fg.getBatchNumber(), fg.getProductName(), basis, null,
                remaining, fg.getUnit(), includeShipments ? shipments(factoryId, fg) : List.of());
    }

    private FinishedBatchTrace candidate(FinishedGoodsBatch fg, String reason) {
        return new FinishedBatchTrace(fg.getId(), fg.getBatchNumber(), fg.getProductName(),
                MatchBasis.CANDIDATE, reason, null, fg.getUnit(), List.of());
    }

    private TraceMatch summarize(List<FinishedBatchTrace> rows, boolean unavailableTarget) {
        if (rows.isEmpty()) {
            return new TraceMatch(MatchStatus.UNMATCHED, unavailableTarget
                    ? "有生产血缘，但没查到可用的本厂成品批" : "没查到可确认归属的成品批",
                    rows, null, null);
        }
        long confirmed = rows.stream().filter(row -> row.basis() != MatchBasis.CANDIDATE).count();
        if (confirmed == 0) {
            return new TraceMatch(MatchStatus.AMBIGUOUS, "成品批归属待核对", rows, null, null);
        }
        if (confirmed != rows.size() || unavailableTarget) {
            return new TraceMatch(MatchStatus.PARTIAL, "仅部分成品批已确认，其余归属待核对", rows, null, null);
        }
        String unit = rows.get(0).unit();
        boolean canTotal = hasText(unit) && rows.stream().allMatch(row ->
                unit.equals(row.unit()) && row.remainingInventory() != null);
        BigDecimal total = canTotal
                ? rows.stream().map(FinishedBatchTrace::remainingInventory).reduce(BigDecimal.ZERO, BigDecimal::add)
                : null;
        return new TraceMatch(MatchStatus.MATCHED, null, rows, total, canTotal ? unit : null);
    }

    private List<TraceShipment> shipments(String factoryId, FinishedGoodsBatch fg) {
        List<TraceShipment> result = new ArrayList<>();
        for (SalesDeliveryItemBatchAllocation allocation :
                allocations.findByFactoryIdAndFinishedGoodsBatchId(factoryId, fg.getId())) {
            Long itemId = itemId(allocation.getDeliveryItemId());
            if (itemId == null) continue;
            deliveryItems.findByIdAndDeliveryRecordFactoryId(itemId, factoryId).ifPresent(item ->
                    addShipment(result, factoryId, fg, item, allocation.getAllocatedQty(),
                            hasText(allocation.getUnit()) ? allocation.getUnit() : item.getUnit()));
        }
        for (SalesDeliveryItem item : deliveryItems.findLegacyShippedLinesForRecall(factoryId, fg.getId(), SHIPPED)) {
            addShipment(result, factoryId, fg, item, item.getDeliveredQuantity(), item.getUnit());
        }
        return result.stream().sorted(Comparator.comparing(TraceShipment::shipmentNumber)
                .thenComparing(TraceShipment::shipmentId)).toList();
    }

    private void addShipment(List<TraceShipment> result, String factoryId, FinishedGoodsBatch fg,
                             SalesDeliveryItem item, BigDecimal quantity, String unit) {
        SalesDeliveryRecord delivery = item.getDeliveryRecord();
        if (delivery == null || !factoryId.equals(delivery.getFactoryId()) || !SHIPPED.contains(delivery.getStatus())
                || "MASTER".equals(delivery.getRecordRole()) || !Objects.equals(fg.getProductTypeId(), item.getProductTypeId())
                || !hasText(delivery.getDeliveryNumber()) || quantity == null || quantity.signum() <= 0) {
            return;
        }
        result.add(new TraceShipment(delivery.getId(), delivery.getDeliveryNumber(), delivery.getCustomerName(),
                quantity, unit));
    }

    private Long itemId(String id) {
        try {
            return Long.valueOf(id);
        } catch (NumberFormatException e) {
            return null;
        }
    }

    private boolean hasText(String value) {
        return value != null && !value.isBlank();
    }
}
