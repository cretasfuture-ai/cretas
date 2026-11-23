package com.cretas.aims.service.quality;

import com.cretas.aims.dto.quality.FactoryRecallDTO.FinishedBatchTrace;
import com.cretas.aims.dto.quality.FactoryRecallDTO.MatchBasis;
import com.cretas.aims.dto.quality.FactoryRecallDTO.MatchStatus;
import com.cretas.aims.dto.quality.FactoryRecallDTO.ShipmentCoverage;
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
import com.cretas.aims.repository.ProductionBatchRepository.RecallProducer;
import com.cretas.aims.repository.inventory.FinishedGoodsBatchRepository;
import com.cretas.aims.repository.inventory.SalesDeliveryItemRepository;
import com.cretas.aims.repository.lineage.BatchLineageEdgeRepository;
import com.cretas.aims.repository.sales.SalesDeliveryItemBatchAllocationRepository;
import com.cretas.aims.service.unit.UnitContractService;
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

import static com.cretas.aims.service.lineage.LineageEdgeRecorder.NODE_FINISHED_BATCH;
import static com.cretas.aims.service.lineage.LineageEdgeRecorder.NODE_PRODUCTION_BATCH;

/** Read-side evidence only. Recall writes use their existing strict batch and shipment checks. */
@Component
@RequiredArgsConstructor
class FactoryRecallTraceReader {
    private static final List<SalesDeliveryStatus> HISTORICALLY_SHIPPED =
            List.of(SalesDeliveryStatus.SHIPPED, SalesDeliveryStatus.DELIVERED, SalesDeliveryStatus.RETURNED);

    private final ProductionBatchRepository productionBatches;
    private final FinishedGoodsBatchRepository finishedBatches;
    private final BatchLineageEdgeRepository lineage;
    private final SalesDeliveryItemBatchAllocationRepository allocations;
    private final SalesDeliveryItemRepository deliveryItems;
    private final UnitContractService units;

    /**
     * Direct lineage wins. Without a direct producer, an exact number must agree with the
     * SKU and any recorded plan. A plan fallback requires one eligible historical producer.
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
                .filter(edge -> usableFinishedEdge(factoryId, edge) && PlanGoodsOwnership.isProductionOutput(edge))
                .map(BatchLineageEdge::getTargetId).collect(Collectors.toSet());
        Map<String, FinishedGoodsBatch> goods = new LinkedHashMap<>();
        if (!linkedIds.isEmpty()) {
            finishedBatches.findByFactoryIdAndIdIn(factoryId, linkedIds)
                    .forEach(fg -> goods.put(fg.getId(), fg));
        }
        finishedBatches.findByFactoryIdAndBatchNumber(factoryId, batch.getBatchNumber())
                .ifPresent(fg -> goods.put(fg.getId(), fg));
        if (hasText(planId)) {
            finishedBatches.findByFactoryIdAndProductionPlanIdAndDeletedAtIsNull(factoryId, planId)
                    .forEach(fg -> goods.put(fg.getId(), fg));
        }
        // Returned stock is a separate lot. Reversed or never-produced rows do not establish output.
        goods.values().removeIf(fg -> !factoryId.equals(fg.getFactoryId()) || fg.getReturnOrderItemId() != null
                || FinishedGoodsBatch.Status.REVERSED.equals(fg.getStatus())
                || (fg.getProducedQuantity() != null && fg.getProducedQuantity().signum() <= 0));
        boolean unavailableTarget = !goods.keySet().containsAll(linkedIds);
        Map<String, List<BatchLineageEdge>> incoming = goods.isEmpty() ? Map.of() :
                lineage.findByFactoryIdAndTargetIdIn(factoryId, goods.keySet()).stream()
                        .filter(edge -> usableFinishedEdge(factoryId, edge))
                        .collect(Collectors.groupingBy(BatchLineageEdge::getTargetId));
        List<RecallProducer> identities = goods.isEmpty() ? List.of() : productionBatches.findRecallProducerIdentities(
                factoryId, planId, goods.values().stream().map(FinishedGoodsBatch::getBatchNumber).distinct().toList());
        boolean planHasProductionEvidence = hasText(planId) && goods.values().stream()
                .filter(fg -> planId.equals(fg.getProductionPlanId()))
                .flatMap(fg -> incoming.getOrDefault(fg.getId(), List.of()).stream())
                .anyMatch(PlanGoodsOwnership::isProductionOutput);
        List<FinishedBatchTrace> rows = new ArrayList<>();
        for (FinishedGoodsBatch fg : goods.values()) {
            var ownership = PlanGoodsOwnership.forRecall(batch, fg, incoming.getOrDefault(fg.getId(), List.of()),
                    identities, planHasProductionEvidence);
            if (ownership != null) rows.add(row(factoryId, fg, ownership, includeShipments));
        }
        rows.sort(Comparator.comparing(FinishedBatchTrace::batchNumber).thenComparing(FinishedBatchTrace::id));
        return summarize(factoryId, rows, unavailableTarget);
    }

    private boolean usableFinishedEdge(String factoryId, BatchLineageEdge edge) {
        return factoryId.equals(edge.getFactoryId()) && edge.getDeletedAt() == null
                && NODE_FINISHED_BATCH.equals(edge.getTargetType());
    }

    private FinishedBatchTrace row(String factoryId, FinishedGoodsBatch fg, PlanGoodsOwnership.RecallOwnership ownership,
                                   boolean includeShipments) {
        boolean attributed = ownership.basis() != MatchBasis.CANDIDATE;
        BigDecimal remaining = !attributed || fg.getProducedQuantity() == null || fg.getShippedQuantity() == null ? null
                : fg.getProducedQuantity().subtract(fg.getShippedQuantity());
        ShipmentRead shipment = includeShipments && attributed ? shipments(factoryId, fg)
                : new ShipmentRead(List.of(), ShipmentCoverage.NOT_CHECKED, null);
        return new FinishedBatchTrace(fg.getId(), fg.getBatchNumber(), fg.getProductName(), ownership.basis(),
                ownership.reason(), remaining, fg.getUnit(), shipment.rows(), shipment.coverage(), shipment.reason());
    }

    private TraceMatch summarize(String factoryId, List<FinishedBatchTrace> rows, boolean unavailableTarget) {
        if (rows.isEmpty()) {
            return new TraceMatch(MatchStatus.UNMATCHED, unavailableTarget
                    ? "有生产血缘，但没查到可用的本厂成品批" : "没查到可确认归属的成品批",
                    rows, null, null);
        }
        long confirmed = rows.stream().filter(row -> row.basis() != MatchBasis.CANDIDATE).count();
        if (confirmed == 0) {
            return new TraceMatch(MatchStatus.AMBIGUOUS, "成品批归属待核对", rows, null, null);
        }
        if (rows.stream().anyMatch(row -> row.basis() == MatchBasis.SHARED_LINEAGE)) {
            return new TraceMatch(MatchStatus.PARTIAL, "涉及混批或冲突血缘，相关数量无法单独归属本生产批", rows, null, null);
        }
        if (confirmed != rows.size() || unavailableTarget) {
            return new TraceMatch(MatchStatus.PARTIAL, "仅部分成品批已确认，其余归属待核对", rows, null, null);
        }
        String displayUnit = rows.get(0).unit();
        boolean canTotal = rows.stream().allMatch(row ->
                sameStorageUnit(factoryId, displayUnit, row.unit()) && row.remainingInventory() != null);
        BigDecimal total = canTotal
                ? rows.stream().map(FinishedBatchTrace::remainingInventory).reduce(BigDecimal.ZERO, BigDecimal::add)
                : null;
        return new TraceMatch(MatchStatus.MATCHED, null, rows, total,
                canTotal ? units.storageUnit(factoryId, displayUnit) : null);
    }

    private ShipmentRead shipments(String factoryId, FinishedGoodsBatch fg) {
        List<TraceShipment> result = new ArrayList<>();
        boolean missingEvidence = false;
        for (SalesDeliveryItemBatchAllocation allocation :
                allocations.findByFactoryIdAndFinishedGoodsBatchId(factoryId, fg.getId())) {
            Long itemId = itemId(allocation.getDeliveryItemId());
            SalesDeliveryItem item = itemId == null ? null
                    : deliveryItems.findByIdAndDeliveryRecordFactoryId(itemId, factoryId).orElse(null);
            if (item == null || !factoryId.equals(allocation.getFactoryId())
                    || !fg.getId().equals(allocation.getFinishedGoodsBatchId())) {
                missingEvidence = true;
            } else {
                missingEvidence |= !addShipment(result, factoryId, fg, item, allocation.getAllocatedQty(),
                        hasText(allocation.getUnit()) ? allocation.getUnit() : item.getUnit());
            }
        }
        for (SalesDeliveryItem item : deliveryItems.findLegacyShippedLinesForRecall(factoryId, fg.getId(), HISTORICALLY_SHIPPED)) {
            missingEvidence |= !addShipment(result, factoryId, fg, item, item.getDeliveredQuantity(), item.getUnit());
        }
        List<TraceShipment> rows = result.stream().sorted(Comparator.comparing(TraceShipment::shipmentNumber)
                .thenComparing(TraceShipment::shipmentId)).toList();
        boolean allComparable = hasText(units.storageUnit(factoryId, fg.getUnit())) && rows.stream().allMatch(shipment ->
                sameStorageUnit(factoryId, fg.getUnit(), shipment.unit()));
        if (!allComparable) {
            return new ShipmentRead(rows, ShipmentCoverage.INCOMPLETE, "出货与库存单位无法直接核对，以下仅为已查到的明细");
        }
        BigDecimal observed = rows.stream().map(TraceShipment::quantity).reduce(BigDecimal.ZERO, BigDecimal::add);
        if (missingEvidence || fg.getShippedQuantity() == null || observed.compareTo(fg.getShippedQuantity()) != 0) {
            return new ShipmentRead(rows, ShipmentCoverage.INCOMPLETE, "出货明细缺失或与库存已发数量不一致，出货范围不全");
        }
        return new ShipmentRead(rows, ShipmentCoverage.COMPLETE, null);
    }

    private boolean addShipment(List<TraceShipment> result, String factoryId, FinishedGoodsBatch fg,
                                SalesDeliveryItem item, BigDecimal quantity, String unit) {
        SalesDeliveryRecord delivery = item.getDeliveryRecord();
        if (delivery == null || !factoryId.equals(delivery.getFactoryId()) || delivery.getStatus() == null) return false;
        if (!HISTORICALLY_SHIPPED.contains(delivery.getStatus()) || "MASTER".equals(delivery.getRecordRole())) return true;
        if (!Objects.equals(fg.getProductTypeId(), item.getProductTypeId())
                || !hasText(delivery.getDeliveryNumber()) || quantity == null || quantity.signum() <= 0) {
            return false;
        }
        result.add(new TraceShipment(delivery.getId(), delivery.getDeliveryNumber(), delivery.getCustomerName(),
                quantity, unit, delivery.getStatus().name()));
        return true;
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

    private boolean sameStorageUnit(String factoryId, String left, String right) {
        String canonicalLeft = units.storageUnit(factoryId, left);
        String canonicalRight = units.storageUnit(factoryId, right);
        return hasText(canonicalLeft) && Objects.equals(canonicalLeft, canonicalRight);
    }

    private record ShipmentRead(List<TraceShipment> rows, ShipmentCoverage coverage, String reason) { }
}
