package com.cretas.aims.service.quality;

import com.cretas.aims.dto.quality.FactoryRecallDTO;
import com.cretas.aims.dto.traceability.TraceabilityDTO;
import com.cretas.aims.entity.ProductionBatch;
import com.cretas.aims.entity.enums.ProductionBatchStatus;
import com.cretas.aims.entity.enums.QualityStatus;
import com.cretas.aims.entity.enums.SalesDeliveryStatus;
import com.cretas.aims.entity.enums.TransferItemType;
import com.cretas.aims.entity.enums.TransferStatus;
import com.cretas.aims.entity.enums.TransferType;
import com.cretas.aims.entity.inventory.FinishedGoodsBatch;
import com.cretas.aims.entity.inventory.InternalTransfer;
import com.cretas.aims.entity.inventory.InternalTransferItem;
import com.cretas.aims.entity.inventory.ReturnOrder;
import com.cretas.aims.entity.inventory.SalesDeliveryItem;
import com.cretas.aims.entity.inventory.SalesDeliveryRecord;
import com.cretas.aims.entity.inventory.SalesOrder;
import com.cretas.aims.entity.inventory.SalesOrderItem;
import com.cretas.aims.entity.lineage.BatchLineageEdge;
import com.cretas.aims.entity.sales.SalesDeliveryItemBatchAllocation;
import com.cretas.aims.exception.BusinessException;
import com.cretas.aims.integration.DisposablePostgresTargetGuard;
import com.cretas.aims.service.TraceabilityService;
import com.cretas.aims.service.finance.AccountingPeriodService;
import com.cretas.aims.service.finance.ArApService;
import com.cretas.aims.service.impl.LinkArrayServiceImpl;
import com.cretas.aims.service.inventory.impl.ReturnOrderServiceImpl;
import com.cretas.aims.service.unit.UnitContractService;
import com.cretas.aims.service.unit.impl.UnitContractServiceImpl;
import jakarta.persistence.EntityManager;
import jakarta.persistence.LockModeType;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.mock.mockito.MockBean;
import org.springframework.context.annotation.Import;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

import java.math.BigDecimal;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.SQLException;
import java.time.Duration;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.Executors;
import java.util.concurrent.Callable;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.function.Supplier;
import java.util.stream.Collectors;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.awaitility.Awaitility.await;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.when;

@SpringBootTest(classes = FactoryRecallPostgresRepositoryQueryValidationTest.Runtime.class,
        webEnvironment = SpringBootTest.WebEnvironment.NONE, properties = {
        "spring.flyway.enabled=false", "spring.jpa.hibernate.ddl-auto=create", "spring.sql.init.mode=never",
        "spring.jpa.database-platform=org.hibernate.dialect.PostgreSQLDialect", "spring.jpa.show-sql=false",
        "spring.jpa.properties.hibernate.dialect=org.hibernate.dialect.PostgreSQLDialect",
        "spring.datasource.driver-class-name=org.postgresql.Driver",
        "spring.datasource.hikari.data-source-properties.stringtype=unspecified",
        "logging.level.org.hibernate.tool.schema.internal.ExceptionHandlerLoggedImpl=ERROR",
        "management.endpoint.health.validate-group-membership=false"
})
@Import({LinkArrayServiceImpl.class, ReturnOrderServiceImpl.class, FactoryRecallFollowUpService.class,
        QualityDispositionInventoryService.class})
@EnabledIfEnvironmentVariable(named = "CRETAS_WORKFLOW_PG_VERIFY", matches = "true")
class FactoryRecallLineageWritePostgresContractTest {
    private static final String FACTORY = "QA-RECALL-WRITE";
    private static final String OTHER = "QA-RECALL-OTHER";
    private static final String SCHEMA = "recall_write_" + UUID.randomUUID().toString().replace("-", "");
    private static final LocalDateTime SHIPPED_AT = LocalDateTime.of(2026, 10, 2, 12, 0);

    @MockBean private TraceabilityService traceability;
    @MockBean private UnitContractService units;
    @MockBean private AccountingPeriodService periods;
    @MockBean private ArApService arAp;
    @Autowired private FactoryRecallService recall;
    @Autowired private FactoryRecallFollowUpService followUp;
    @Autowired private QualityDispositionInventoryService disposition;
    @Autowired private JdbcTemplate jdbc;
    @Autowired private EntityManager em;
    @Autowired private PlatformTransactionManager transactionManager;

    @BeforeAll
    static void createSchema() throws SQLException {
        try (var connection = connect(); var statement = connection.createStatement()) {
            statement.execute("CREATE SCHEMA " + SCHEMA);
        }
    }

    @AfterAll
    static void dropSchema() throws SQLException {
        try (var connection = connect(); var statement = connection.createStatement()) {
            statement.execute("DROP SCHEMA IF EXISTS " + SCHEMA + " CASCADE");
        }
    }

    @DynamicPropertySource
    static void datasource(DynamicPropertyRegistry registry) {
        registry.add("spring.datasource.url", FactoryRecallLineageWritePostgresContractTest::url);
        registry.add("spring.datasource.username", () -> System.getenv("CRETAS_WORKFLOW_PG_USER"));
        registry.add("spring.datasource.password", FactoryRecallLineageWritePostgresContractTest::password);
        registry.add("spring.datasource.hikari.connection-init-sql", () -> "SET search_path TO " + SCHEMA);
        registry.add("spring.jpa.properties.hibernate.default_schema", () -> SCHEMA);
    }

    @BeforeEach
    void prepareFixture() {
        assertThat(jdbc.queryForObject("SELECT version()", String.class)).startsWith("PostgreSQL");
        assertThat(jdbc.queryForObject("SELECT current_schema()", String.class)).isEqualTo(SCHEMA);
        when(units.storageUnit(anyString(), anyString())).thenAnswer(call ->
                UnitContractServiceImpl.crossLanguageCode(call.getArgument(1)));
        jdbc.execute("DO $$ DECLARE r record; BEGIN FOR r IN SELECT conrelid::regclass AS t, conname "
                + "FROM pg_constraint WHERE contype = 'f' AND connamespace = '" + SCHEMA + "'::regnamespace LOOP "
                + "EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I', r.t, r.conname); END LOOP; END $$");
    }

    @Test
    void sameNumberKeepsLegacyRowsAndReadsOldOpenEvent() {
        var batchId = tx(() -> {
            var batch = production("LEGACY", "SKU-LEGACY", "box");
            stock("legacy-stock", "LEGACY", FACTORY, "SKU-LEGACY", "box", "2");
            var order = orderLine("legacy", "SKU-LEGACY", "盒");
            shipmentLine(delivery("legacy-sale", order, "LEGACY"), order, "legacy-stock", "LEGACY", "盒", "2");
            return batch.getId();
        });
        when(traceability.getFullTrace(FACTORY, "LEGACY")).thenReturn(TraceabilityDTO.FullTraceResponse.builder()
                .shipments(List.of(TraceabilityDTO.ShipmentInfo.builder().shipmentNumber("legacy-sale")
                        .quantity(2d).unit("盒").build())).build());

        var result = recall.create(FACTORY, batchId, "核对同号成品", 7L);
        assertThat(result.getScopeIncomplete()).isFalse();
        assertThat(result.getShipments()).singleElement().extracting(FactoryRecallDTO.ShipmentView::getShipmentId)
                .isEqualTo("legacy-sale");
        assertThat(linkTargets(result.getId(), "PRODUCTION_BATCH")).containsExactly(batchId.toString());
        assertThat(linkTargets(result.getId(), "SALES_DELIVERY")).containsExactly("legacy-sale");
        assertThat(linkTargets(result.getId(), "FINISHED_GOODS_BATCH")).isEmpty();
        assertThat(facts(result.getId())).hasSize(1);
        assertThat(stockStatus("legacy-stock")).isEqualTo("DEFECTIVE");

        jdbc.update("UPDATE recall_actions SET execution_notes = (execution_notes::jsonb - 'scope')::text WHERE recall_event_id = ?", result.getId());
        tx(() -> {
            stock("newly-traced", "LATE-OUTPUT", FACTORY, "SKU-LEGACY", "box", "0");
            edge(em.find(ProductionBatch.class, batchId), "newly-traced");
            return null;
        });
        assertThat(recall.create(FACTORY, batchId, "重试", 7L).getId()).isEqualTo(result.getId());
        assertThat(recall.get(FACTORY, result.getId()).getShipments()).hasSize(1);
        assertThat(stockStatus("newly-traced")).isEqualTo("AVAILABLE");
    }

    @Test
    void stockAndMasterShipmentAloneStillReturnOriginal409() {
        Long batchId = tx(() -> {
            var batch = production("MASTER-ONLY", "SKU-MASTER", "case");
            stock("master-stock", "MASTER-ONLY", FACTORY, "SKU-MASTER", "case", "0");
            var order = orderLine("master-only", "SKU-MASTER", "case");
            shipmentLine(delivery("master-only", order, "MASTER"), order, "master-stock", "MASTER-ONLY", "case", "2");
            return batch.getId();
        });
        when(traceability.getFullTrace(FACTORY, "MASTER-ONLY")).thenReturn(TraceabilityDTO.FullTraceResponse.builder()
                .shipments(List.of(TraceabilityDTO.ShipmentInfo.builder().shipmentNumber("master-only")
                        .quantity(2d).unit("case").build())).build());
        var error = assertThrows(BusinessException.class, () -> recall.create(FACTORY, batchId, "核查母单", 7L));
        assertThat(error.getCode()).isEqualTo(409);
        assertThat(error.getErrorCode()).isEqualTo("RECALL_SHIPMENT_EVIDENCE_REQUIRED");
        assertThat(error.getMessage()).isEqualTo("该批次没有可量化的已发货记录，不能发起召回");
        assertThat(stockStatus("master-stock")).isEqualTo("AVAILABLE");
    }

    @Test
    void frozenScopeExcludesOtherTenantsSkusReturnsAndSharedGoodsAndDrivesReturnsAndClose() {
        Fixture f = twoLots("BOUND");
        tx(() -> {
            var batch = em.find(ProductionBatch.class, f.batchId());
            var sharedProducer = production("SHARED-PRODUCER", f.sku(), "g");
            stock("bound-foreign", "FOREIGN", OTHER, f.sku(), "g", "1");
            stock("bound-wrong-sku", "WRONG-SKU", FACTORY, "OTHER-SKU", "g", "1");
            stock("bound-return", "RTN-BOUND-0", FACTORY, f.sku(), "g", "1").setReturnOrderItemId(800L);
            stock("bound-shared", "SHARED", FACTORY, f.sku(), "g", "1");
            stock("bound-candidate", "BOUND", FACTORY, f.sku(), "g", "1");
            for (String id : List.of("bound-foreign", "bound-wrong-sku", "bound-return", "bound-shared")) edge(batch, id);
            edge(sharedProducer, "bound-shared");
            edge(sharedProducer, "bound-candidate");
            var order = orderLine("bound-master", f.sku(), "g");
            shipmentLine(delivery("bound-master", order, "MASTER"), order, f.first(), f.firstNumber(), "g", "9");
            return null;
        });
        var created = recall.create(FACTORY, f.batchId(), "确认已知批次", 7L);
        long eventId = created.getId();
        assertThat(created.getScopeIncomplete()).isTrue();
        assertThat(created.getTraceWarning()).contains("范围不全");
        assertThat(linkTargets(eventId, "FINISHED_GOODS_BATCH")).containsExactlyInAnyOrder(f.first(), f.second());
        assertThat(linkTargets(eventId, "SALES_DELIVERY")).containsExactly(f.delivery());
        assertThat(facts(eventId)).singleElement().asString().contains("\"incomplete\":true", f.first(), f.second());
        for (String id : List.of("bound-foreign", "bound-wrong-sku", "bound-return", "bound-shared", "bound-candidate")) {
            assertThat(stockStatus(id)).as(id).isEqualTo("AVAILABLE");
        }
        for (String id : List.of(f.first(), f.second())) {
            assertThat(stockStatus(id)).isEqualTo("DEFECTIVE");
            assertThat(conflict(() -> tx(() -> {
                recall.assertReleaseAllowed(FACTORY, em.find(FinishedGoodsBatch.class, id, LockModeType.PESSIMISTIC_WRITE));
                return null;
            }))).isEqualTo("RECALL_ACTIVE_RELEASE_BLOCKED");
        }
        Long sameNumberProduction = tx(() -> production(f.secondNumber(), f.sku(), "g").getId());
        assertThat(conflict(() -> recall.assertReleaseAllowed(FACTORY, sameNumberProduction)))
                .isEqualTo("RECALL_ACTIVE_RELEASE_BLOCKED");
        assertThat(assertThrows(BusinessException.class, () -> recall.get(OTHER, eventId)).getCode()).isEqualTo(403);
        assertThat(assertThrows(BusinessException.class,
                () -> recall.customerAck(FACTORY, eventId, "bound-master", "母单不能处理", 7L)).getCode()).isEqualTo(409);

        recall.customerAck(FACTORY, eventId, f.delivery(), "客户已回复", 7L);
        var reread = recall.get(FACTORY, eventId);
        assertThat(reread.getShipments()).allMatch(row -> Boolean.TRUE.equals(row.getAcknowledged()));
        Map<String, FactoryRecallDTO.ShipmentView> lines = reread.getShipments().stream()
                .collect(Collectors.toMap(FactoryRecallDTO.ShipmentView::getFinishedBatchNumber, row -> row));
        assertThat(lines).containsOnlyKeys(f.firstNumber(), f.secondNumber());
        String firstKey = lines.get(f.firstNumber()).getReturnShipmentId();
        String secondKey = lines.get(f.secondNumber()).getReturnShipmentId();
        assertThat(conflict(() -> recall.createReturn(FACTORY, eventId, f.delivery(), BigDecimal.ONE, "退货", 7L)))
                .isEqualTo("RECALL_RETURN_BATCH_REQUIRED");
        assertThat(conflict(() -> recall.createReturn(FACTORY, eventId, firstKey, new BigDecimal("2.0001"), "超量", 7L)))
                .isEqualTo("RECALL_RETURN_QUANTITY_EXCEEDED");

        var firstReturn = recall.createReturn(FACTORY, eventId, firstKey, new BigDecimal("2"), "退第一批", 7L);
        var duplicate = recall.createReturn(FACTORY, eventId, firstKey, new BigDecimal("2"), "重试", 7L);
        var secondReturn = recall.createReturn(FACTORY, eventId, secondKey, new BigDecimal("3"), "退第二批", 7L);
        assertThat(duplicate.getId()).isEqualTo(firstReturn.getId());
        assertThat(secondReturn.getId()).isNotEqualTo(firstReturn.getId());
        assertThat(conflict(() -> recall.close(FACTORY, eventId, "待处理", 7L))).isEqualTo("RECALL_CLOSE_BLOCKED");

        // Downstream approvals are separate from the recall workflow. Store completed orders and their exact isolated stock readback.
        recordCompletedReceipt(firstReturn.getId(), f.first(), "g", f.sku());
        recordCompletedReceipt(secondReturn.getId(), f.second(), "g", f.sku());
        jdbc.update("UPDATE finished_goods_batches SET status = 'AVAILABLE' WHERE id = ?", f.second());
        var openStock = assertThrows(BusinessException.class, () -> recall.close(FACTORY, eventId, "已退货", 7L));
        assertThat(openStock.getErrorCode()).isEqualTo("RECALL_CLOSE_BLOCKED");
        assertThat(openStock.getMessage()).contains(f.secondNumber());
        jdbc.update("UPDATE finished_goods_batches SET status = 'DEFECTIVE' WHERE id = ?", f.second());
        tx(() -> {
            stock("bound-late", "BOUND-LATE", FACTORY, f.sku(), "g", "0");
            edge(em.find(ProductionBatch.class, f.batchId()), "bound-late");
            return null;
        });

        assertThat(recall.get(FACTORY, eventId).getCanClose()).isTrue();
        assertThat(conflict(() -> recall.close(FACTORY, eventId, "  ", 7L))).isEqualTo("RECALL_INCOMPLETE_SCOPE_REASON_REQUIRED");
        var closed = recall.close(FACTORY, eventId, "其余血缘与货物去向请独立核实", 7L);
        assertThat(closed.getStatus()).isEqualTo("COMPLETED");
        assertThat(facts(eventId)).anyMatch(note -> note.contains("其余血缘与货物去向请独立核实"));
        assertThat(stockStatus("bound-late")).isEqualTo("AVAILABLE");
        assertThat(recall.hasRecallRecord(FACTORY, sameNumberProduction)).isTrue();
        assertThat(followUp.get(FACTORY, eventId).getStock()).extracting(FactoryRecallDTO.FollowUpStock::getFinishedGoodsBatchId)
                .contains(f.first(), f.second());
    }

    @Test
    void keepsReturnsAndCustomerRepliesSeparateForTwoShipmentsOfTheSameBatch() {
        Fixture f = twoLots("SHIPMENTS");
        String secondDelivery = "SHIPMENTS-extra-sale";
        tx(() -> {
            var order = em.createQuery("SELECT i FROM SalesOrderItem i WHERE i.salesOrderId = :id", SalesOrderItem.class)
                    .setParameter("id", "ORDER-SHIPMENTS").getSingleResult();
            var original = em.find(FinishedGoodsBatch.class, f.first());
            original.setShippedQuantity(new BigDecimal("3"));
            shipmentLine(delivery(secondDelivery, order, "SHIPMENT"), order, f.first(), f.firstNumber(), "g", "1");
            return null;
        });
        var created = recall.create(FACTORY, f.batchId(), "多张出货单", 7L);
        long eventId = created.getId();
        var rows = created.getShipments();
        assertThat(rows).hasSize(3);
        String firstKey = rows.stream().filter(row -> row.getShipmentId().equals(f.delivery())
                && row.getFinishedBatchNumber().equals(f.firstNumber())).findFirst().orElseThrow().getReturnShipmentId();
        recall.customerAck(FACTORY, eventId, f.delivery(), "客户确认第一单", 7L);
        var draft = recall.createReturn(FACTORY, eventId, firstKey, BigDecimal.ONE, "首单退货", 7L);
        var other = recall.get(FACTORY, eventId).getShipments().stream()
                .filter(row -> row.getShipmentId().equals(secondDelivery)).findFirst().orElseThrow();
        assertThat(other.getAcknowledged()).isFalse();
        assertThat(other.getPendingReturnQuantity()).isZero();
        assertThat(other.getRemainingReturnQuantity()).isEqualByComparingTo(BigDecimal.ONE);
        assertThat(recall.createReturn(FACTORY, eventId, other.getReturnShipmentId(), BigDecimal.ONE, "次单退货", 7L).getId())
                .isNotEqualTo(draft.getId());
        assertThat(conflict(() -> recall.close(FACTORY, eventId, "尚未处理第二单", 7L))).isEqualTo("RECALL_CLOSE_BLOCKED");
    }

    @Test
    void transferChildRequiresUniqueProvenSource() {
        var proven = transferFixture("TRANSFER-PROVEN", false);
        var result = recall.create(FACTORY, proven.batchId(), "追查转仓出货", 7L);
        assertThat(result.getScopeIncomplete()).isFalse();
        assertThat(linkTargets(result.getId(), "FINISHED_GOODS_BATCH"))
                .containsExactlyInAnyOrder(proven.first(), proven.second());
        assertThat(result.getShipments()).singleElement().extracting(FactoryRecallDTO.ShipmentView::getFinishedBatchNumber)
                .isEqualTo(proven.secondNumber());
        assertThat(stockStatus(proven.second())).isEqualTo("DEFECTIVE");

        var mixed = transferFixture("TRANSFER-MIXED", true);
        var partial = recall.create(FACTORY, mixed.batchId(), "调拨待核对", 7L);
        assertThat(partial.getScopeIncomplete()).isTrue();
        assertThat(linkTargets(partial.getId(), "FINISHED_GOODS_BATCH")).containsExactly(mixed.first());
        assertThat(linkTargets(partial.getId(), "SALES_DELIVERY")).containsExactly(mixed.delivery());
        assertThat(stockStatus(mixed.second())).isEqualTo("AVAILABLE");
    }

    @Test
    void concurrentRequestsLockEachLotInIdOrderAndDeduplicate() throws Exception {
        Fixture f = twoLots("LOCK");
        try (var gate = connect(); var probe = connect(); var pool = Executors.newVirtualThreadPerTaskExecutor()) {
            gate.setAutoCommit(false);
            probe.setAutoCommit(false);
            lock(gate, f.second(), false);
            var first = pool.submit(() -> recall.create(FACTORY, f.batchId(), "并发一", 7L));
            try {
                int firstPid = await().atMost(Duration.ofSeconds(15)).until(() -> jdbc.queryForObject("""
                        SELECT MAX(pid) FROM pg_stat_activity WHERE datname = current_database()
                        AND wait_event_type = 'Lock' AND query LIKE ? AND lower(query) LIKE 'select%for %update%'
                        """, Integer.class, "%" + SCHEMA + ".finished_goods_batches%"), java.util.Objects::nonNull);
                assertThatThrownBy(() -> lock(probe, f.first(), true)).isInstanceOfSatisfying(SQLException.class,
                        error -> assertThat(error.getSQLState()).isEqualTo("55P03"));
                probe.rollback();
                var second = pool.submit(() -> recall.create(FACTORY, f.batchId(), "并发二", 7L));
                await().atMost(Duration.ofSeconds(15)).until(() -> jdbc.queryForObject("""
                        SELECT COUNT(*) FROM pg_stat_activity WHERE datname = current_database()
                        AND wait_event_type = 'Lock' AND ? = ANY(pg_blocking_pids(pid))
                        """, Integer.class, firstPid) > 0);
                gate.commit();
                var one = first.get(15, TimeUnit.SECONDS);
                var two = second.get(15, TimeUnit.SECONDS);
                assertThat(one.getId()).isEqualTo(two.getId());
                assertThat(facts(one.getId())).hasSize(1);
                assertThat(linkTargets(one.getId(), "FINISHED_GOODS_BATCH")).containsExactlyInAnyOrder(f.first(), f.second());
            } finally {
                gate.rollback();
            }
        }
    }

    @ParameterizedTest
    @ValueSource(booleans = {true, false})
    void recallRaceWithPassedBatchReleaseKeepsLinkedGoodsIsolated(boolean recallFirst) throws Exception {
        String prefix = recallFirst ? "PLAN-FREEZE-FIRST" : "PLAN-RELEASE-FIRST";
        String plan = "P-" + prefix;
        String unrelated = prefix + "-free";
        Long siblingId = tx(() -> {
            var sibling = production(prefix + "-OTHER", "SKU-" + prefix, "g");
            sibling.setProductionPlanId(plan);
            sibling.setQualityStatus(QualityStatus.PASSED);
            return sibling.getId();
        });
        Fixture f = twoLots(prefix);
        tx(() -> {
            var anchor = em.find(ProductionBatch.class, f.batchId());
            anchor.setProductionPlanId(plan);
            anchor.setQualityStatus(QualityStatus.PASSED);
            for (String id : List.of(f.first(), f.second())) {
                var batch = em.find(FinishedGoodsBatch.class, id);
                batch.setProductionPlanId(plan);
                batch.setStatus(FinishedGoodsBatch.Status.DEFECTIVE);
            }
            var batch = stock(unrelated, prefix + "-UNRELATED", FACTORY, f.sku(), "g", "0");
            batch.setProductionPlanId(plan);
            batch.setStatus(FinishedGoodsBatch.Status.DEFECTIVE);
            edge(em.find(ProductionBatch.class, siblingId), unrelated);
            return null;
        });
        assertThat(siblingId).isLessThan(f.batchId());
        assertThat(disposition.listPassedBatchesWithHeldGoods(FACTORY)).filteredOn(item -> plan.equals(item.productionPlanId()))
                .singleElement().extracting(QualityDispositionInventoryService.HeldGoodsBatch::releasableNow).isEqualTo(3);

        var firstPid = new CompletableFuture<Integer>();
        var letFirstCommit = new CountDownLatch(1);
        Callable<FactoryRecallDTO.RecallView> freeze = () -> tx(() -> {
            var result = recall.create(FACTORY, f.batchId(), "计划级放行并发核对", 7L);
            if (recallFirst) {
                // Corrected live lineage points at the other batch. The freeze link still names the exact goods.
                assertThat(jdbc.update("UPDATE batch_lineage_edges SET source_id = ? WHERE factory_id = ? AND target_id = ?",
                        siblingId.toString(), FACTORY, f.first())).isEqualTo(1);
                waitBeforeCommit(firstPid, letFirstCommit);
            }
            return result;
        });
        Callable<QualityDispositionInventoryService.InventoryDispositionResult> release = () -> tx(() -> {
            var result = disposition.releaseHeldGoodsOfPassedBatch(FACTORY, siblingId);
            if (!recallFirst) waitBeforeCommit(firstPid, letFirstCommit);
            return result;
        });
        try (var threads = Executors.newVirtualThreadPerTaskExecutor()) {
            var freezeResult = recallFirst ? threads.submit(freeze) : null;
            var releaseResult = recallFirst ? null : threads.submit(release);
            try {
                int blocker = firstPid.get(20, TimeUnit.SECONDS);
                if (recallFirst) releaseResult = threads.submit(release);
                else freezeResult = threads.submit(freeze);
                await().atMost(Duration.ofSeconds(15)).until(() -> jdbc.queryForObject("""
                        SELECT COUNT(*) FROM pg_stat_activity WHERE datname = current_database()
                        AND wait_event_type = 'Lock' AND ? = ANY(pg_blocking_pids(pid))
                        """, Integer.class, blocker) > 0);
                letFirstCommit.countDown();
                var event = freezeResult.get(20, TimeUnit.SECONDS);
                var result = releaseResult.get(20, TimeUnit.SECONDS);
                assertThat(stockStatus(unrelated)).isEqualTo("AVAILABLE");
                assertThat(stockStatus(f.first())).isEqualTo("DEFECTIVE");
                assertThat(stockStatus(f.second())).isEqualTo("DEFECTIVE");
                if (recallFirst) {
                    assertThat(result.getFinishedGoodsReleased()).isEqualTo(1);
                    assertThat(result.getFinishedGoodsHeld()).isEqualTo(2);
                    assertThat(result.getFinishedGoodsNotice()).contains("召回批次的成品 2 个");
                    jdbc.update("UPDATE recall_events SET status = 'COMPLETED' WHERE id = ?", event.getId());
                    var repeat = disposition.releaseHeldGoodsOfPassedBatch(FACTORY, siblingId);
                    assertThat(repeat.getFinishedGoodsReleased()).isZero();
                    assertThat(repeat.getFinishedGoodsHeld()).isEqualTo(2);
                    assertThat(repeat.getFinishedGoodsNotice()).contains("召回批次的成品 2 个");
                    assertThat(disposition.listPassedBatchesWithHeldGoods(FACTORY)).noneMatch(item -> plan.equals(item.productionPlanId()));
                } else {
                    assertThat(result.getFinishedGoodsReleased()).isEqualTo(3);
                    assertThat(result.getFinishedGoodsHeld()).isZero();
                }
            } finally {
                letFirstCommit.countDown();
            }
        }
    }

    private void waitBeforeCommit(CompletableFuture<Integer> firstPid, CountDownLatch letFirstCommit) {
        firstPid.complete(jdbc.queryForObject("SELECT pg_backend_pid()", Integer.class));
        try {
            assertThat(letFirstCommit.await(25, TimeUnit.SECONDS)).isTrue();
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new AssertionError("Interrupted before committing the first transaction", e);
        }
    }

    @Test
    void failureAfterFreezeAndLinksRollsEverythingBack() {
        Fixture f = twoLots("ROLLBACK");
        jdbc.execute("ALTER TABLE recall_actions ADD CONSTRAINT recall_test_reject_audit "
                + "CHECK (execution_notes NOT LIKE '%ROLLBACK-A%')");
        try {
            assertThatThrownBy(() -> recall.create(FACTORY, f.batchId(), "回滚验证", 7L))
                    .hasStackTraceContaining("recall_test_reject_audit");
            assertThat(stockStatus(f.first())).isEqualTo("AVAILABLE");
            assertThat(stockStatus(f.second())).isEqualTo("AVAILABLE");
            assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM recall_events WHERE trigger_reason = '回滚验证'", Long.class)).isZero();
            assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM business_links WHERE owner_type = 'RECALL_EVENT' AND target_id IN (?, ?, ?, ?)",
                    Long.class, f.batchId().toString(), f.first(), f.second(), f.delivery())).isZero();
            assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM recall_actions WHERE execution_notes LIKE '%ROLLBACK-A%'", Long.class)).isZero();
        } finally {
            jdbc.execute("ALTER TABLE recall_actions DROP CONSTRAINT recall_test_reject_audit");
        }
        var retry = recall.create(FACTORY, f.batchId(), "回滚后重试", 7L);
        assertThat(stockStatus(f.first())).isEqualTo("DEFECTIVE");
        assertThat(stockStatus(f.second())).isEqualTo("DEFECTIVE");
        assertThat(facts(retry.getId())).hasSize(1);
    }

    private Fixture twoLots(String prefix) {
        return tx(() -> {
            var f = fixture(prefix);
            var batch = production(prefix, f.sku(), "g");
            stock(f.first(), f.firstNumber(), FACTORY, f.sku(), "g", "2");
            stock(f.second(), f.secondNumber(), FACTORY, f.sku(), "g", "3");
            edge(batch, f.second()); // Discover in reverse order. Stock locks still follow IDs.
            edge(batch, f.first());
            var order = orderLine(prefix, f.sku(), "g");
            var delivery = delivery(f.delivery(), order, "SHIPMENT");
            shipmentLine(delivery, order, f.first(), f.firstNumber(), "g", "2");
            shipmentLine(delivery, order, f.second(), f.secondNumber(), "g", "3");
            return f.withBatch(batch.getId());
        });
    }

    private Fixture transferFixture(String prefix, boolean mixed) {
        return tx(() -> {
            var f = fixture(prefix);
            var batch = production(prefix, f.sku(), "kg");
            var source = historicalStock(f.first(), f.firstNumber(), f.sku(), mixed ? "2" : "0", SHIPPED_AT.minusDays(1));
            var child = historicalStock(f.second(), f.secondNumber(), f.sku(), mixed ? "0" : "2", SHIPPED_AT.plusSeconds(1));
            if (mixed) {
                var peer = historicalStock(prefix + "-peer", prefix + "-PEER", f.sku(), "0", SHIPPED_AT.minusHours(1));
                peer.setDeletedAt(SHIPPED_AT.plusDays(2));
            }
            edge(batch, source.getId());
            InternalTransfer transfer = new InternalTransfer();
            transfer.setId(prefix);
            transfer.setTransferNumber(prefix);
            transfer.setSourceFactoryId(FACTORY);
            transfer.setTargetFactoryId(FACTORY);
            transfer.setSourceWarehouseId("QA-WH-1");
            transfer.setTargetWarehouseId("QA-WH-2");
            transfer.setTransferDate(SHIPPED_AT.toLocalDate());
            transfer.setTransferType(TransferType.WAREHOUSE_TO_WAREHOUSE);
            transfer.setStatus(TransferStatus.CONFIRMED);
            transfer.setShippedAt(SHIPPED_AT);
            em.persist(transfer);
            InternalTransferItem item = new InternalTransferItem();
            item.setTransferId(transfer.getId());
            item.setItemType(TransferItemType.FINISHED_GOODS);
            item.setProductTypeId(f.sku());
            item.setSourceBatchId(source.getId());
            item.setTargetBatchId(child.getId());
            item.setQuantity(new BigDecimal("5"));
            item.setReceivedQuantity(new BigDecimal("5"));
            item.setUnit("kg");
            em.persist(item);
            var order = orderLine(prefix, f.sku(), "kg");
            var sold = mixed ? source : child;
            shipmentLine(delivery(f.delivery(), order, "SHIPMENT"), order, sold.getId(), sold.getBatchNumber(), "kg", "2");
            return f.withBatch(batch.getId());
        });
    }

    private static Fixture fixture(String prefix) {
        return new Fixture(null, "SKU-" + prefix, prefix + "-1", prefix + "-2", prefix + "-A", prefix + "-B", prefix + "-sale");
    }

    private ProductionBatch production(String number, String sku, String unit) {
        var batch = new ProductionBatch();
        batch.setFactoryId(FACTORY);
        batch.setBatchNumber(number);
        batch.setProductTypeId(sku);
        batch.setProductName("测试品 " + sku);
        batch.setQuantity(BigDecimal.TEN);
        batch.setUnit(unit);
        batch.setStatus(ProductionBatchStatus.COMPLETED);
        em.persist(batch);
        return batch;
    }

    private FinishedGoodsBatch stock(String id, String number, String factory, String sku, String unit, String shipped) {
        var stock = new FinishedGoodsBatch();
        stock.setId(id);
        stock.setFactoryId(factory);
        stock.setBatchNumber(number);
        stock.setProductTypeId(sku);
        stock.setStatus(FinishedGoodsBatch.Status.AVAILABLE);
        stock.setProducedQuantity(BigDecimal.TEN);
        stock.setShippedQuantity(new BigDecimal(shipped));
        stock.setReservedQuantity(BigDecimal.ZERO);
        stock.setUnit(unit);
        stock.setWarehouseId("QA-WH-1");
        em.persist(stock);
        return stock;
    }

    private FinishedGoodsBatch historicalStock(String id, String number, String sku, String shipped,
                                               LocalDateTime createdAt) {
        var stock = stock(id, number, FACTORY, sku, "kg", shipped);
        // Auditing can set @CreatedDate on persist in a shared test JVM. Seed the historical time after insert.
        em.flush();
        assertThat(jdbc.update("UPDATE finished_goods_batches SET created_at = ? WHERE factory_id = ? AND id = ?",
                createdAt, FACTORY, id)).isEqualTo(1);
        return stock;
    }

    private void edge(ProductionBatch production, String stockId) {
        var edge = new BatchLineageEdge();
        edge.setFactoryId(FACTORY);
        edge.setEdgeType("PRODUCTION_TO_FINISHED");
        edge.setSourceType("PRODUCTION_BATCH");
        edge.setSourceId(production.getId().toString());
        edge.setTargetType("FINISHED_BATCH");
        edge.setTargetId(stockId);
        em.persist(edge);
    }

    private SalesOrderItem orderLine(String id, String sku, String unit) {
        var order = new SalesOrder();
        order.setId("ORDER-" + id);
        order.setFactoryId(FACTORY);
        order.setOrderNumber(id);
        order.setCustomerId("QA-CUSTOMER");
        order.setOrderDate(LocalDate.of(2026, 10, 1));
        order.setCreatedBy(7L);
        em.persist(order);
        var line = new SalesOrderItem();
        line.setSalesOrderId(order.getId());
        line.setProductTypeId(sku);
        line.setQuantity(BigDecimal.TEN);
        line.setUnit(unit);
        line.setUnitPrice(BigDecimal.ONE);
        em.persist(line);
        return line;
    }

    private SalesDeliveryRecord delivery(String id, SalesOrderItem orderLine, String role) {
        var delivery = new SalesDeliveryRecord();
        delivery.setId(id);
        delivery.setFactoryId(FACTORY);
        delivery.setDeliveryNumber(id);
        delivery.setDeliveryDate(SHIPPED_AT.toLocalDate());
        delivery.setCustomerId("QA-CUSTOMER");
        delivery.setSalesOrderId(orderLine.getSalesOrderId());
        delivery.setStatus(SalesDeliveryStatus.SHIPPED);
        delivery.setRecordRole(role);
        delivery.setShippedBy(7L);
        em.persist(delivery);
        return delivery;
    }

    private void shipmentLine(SalesDeliveryRecord delivery, SalesOrderItem orderLine, String stockId,
                              String stockNumber, String unit, String quantity) {
        var line = new SalesDeliveryItem();
        line.setDeliveryRecordId(delivery.getId());
        line.setSalesOrderItemId(orderLine.getId());
        line.setProductTypeId(orderLine.getProductTypeId());
        line.setDeliveredQuantity(new BigDecimal(quantity));
        line.setUnit(unit);
        line.setUnitPrice(BigDecimal.ONE);
        em.persist(line);
        var allocation = new SalesDeliveryItemBatchAllocation();
        allocation.setFactoryId(FACTORY);
        allocation.setDeliveryItemId(line.getId().toString());
        allocation.setFinishedGoodsBatchId(stockId);
        allocation.setBatchNumber(stockNumber);
        allocation.setAllocatedQty(new BigDecimal(quantity));
        allocation.setUnit(unit);
        em.persist(allocation);
    }

    private void recordCompletedReceipt(String returnId, String originalBatch, String unit, String sku) {
        tx(() -> {
            var order = em.find(ReturnOrder.class, returnId);
            var item = order.getItems().getFirst();
            assertThat(item.getSourceFinishedGoodsBatchId()).isEqualTo(originalBatch);
            var stock = stock("return-" + returnId, "RTN-" + order.getReturnNumber() + "-1", FACTORY, sku, unit, "0");
            stock.setProducedQuantity(item.getQuantity());
            stock.setReturnOrderItemId(item.getId());
            stock.setStatus(FinishedGoodsBatch.Status.DEFECTIVE);
            order.setStatus(com.cretas.aims.entity.enums.ReturnOrderStatus.COMPLETED);
            return null;
        });
    }

    private <T> T tx(Supplier<T> action) {
        return new TransactionTemplate(transactionManager).execute(ignored -> action.get());
    }

    private String stockStatus(String id) {
        return jdbc.queryForObject("SELECT status FROM finished_goods_batches WHERE id = ?", String.class, id);
    }

    private List<String> linkTargets(long eventId, String type) {
        return jdbc.queryForList("SELECT target_id FROM business_links WHERE owner_type = 'RECALL_EVENT' AND owner_id = ? AND target_type = ?",
                String.class, String.valueOf(eventId), type);
    }

    private List<String> facts(long eventId) {
        return jdbc.queryForList("SELECT execution_notes FROM recall_actions WHERE recall_event_id = ?", String.class, eventId);
    }

    private static String conflict(org.junit.jupiter.api.function.Executable action) {
        var ex = assertThrows(BusinessException.class, action);
        assertThat(ex.getCode()).isEqualTo(409);
        return ex.getErrorCode();
    }

    private static void lock(Connection connection, String id, boolean immediate) throws SQLException {
        try (var statement = connection.prepareStatement("SELECT id FROM " + SCHEMA
                + ".finished_goods_batches WHERE id = ? FOR UPDATE" + (immediate ? " NOWAIT" : ""))) {
            statement.setString(1, id);
            try (var rows = statement.executeQuery()) { assertThat(rows.next()).isTrue(); }
        }
    }

    private static String url() {
        return DisposablePostgresTargetGuard.requireSafeUrl(System.getenv("CRETAS_WORKFLOW_PG_URL"));
    }

    private static String password() { return System.getenv().getOrDefault("CRETAS_WORKFLOW_PG_PASSWORD", ""); }

    private static Connection connect() throws SQLException {
        return DriverManager.getConnection(url(), System.getenv("CRETAS_WORKFLOW_PG_USER"), password());
    }

    private record Fixture(Long batchId, String sku, String first, String second,
                           String firstNumber, String secondNumber, String delivery) {
        Fixture withBatch(Long id) { return new Fixture(id, sku, first, second, firstNumber, secondNumber, delivery); }
    }
}
