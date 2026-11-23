package com.cretas.aims.service.quality;

import com.cretas.aims.controller.FactoryRecallController;
import com.cretas.aims.entity.ProductionBatch;
import com.cretas.aims.entity.enums.ProductionBatchStatus;
import com.cretas.aims.entity.enums.SalesDeliveryStatus;
import com.cretas.aims.entity.inventory.FinishedGoodsBatch;
import com.cretas.aims.entity.inventory.SalesDeliveryItem;
import com.cretas.aims.entity.inventory.SalesDeliveryRecord;
import com.cretas.aims.entity.lineage.BatchLineageEdge;
import com.cretas.aims.entity.sales.SalesDeliveryItemBatchAllocation;
import com.cretas.aims.integration.DisposablePostgresTargetGuard;
import com.cretas.aims.repository.ProductionBatchRepository;
import com.cretas.aims.service.LinkArrayService;
import com.cretas.aims.service.TraceabilityService;
import com.cretas.aims.service.inventory.ReturnOrderService;
import com.cretas.aims.service.unit.UnitContractService;
import jakarta.persistence.EntityManager;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.autoconfigure.EnableAutoConfiguration;
import org.springframework.boot.autoconfigure.domain.EntityScan;
import org.springframework.boot.autoconfigure.security.servlet.SecurityAutoConfiguration;
import org.springframework.boot.autoconfigure.security.servlet.UserDetailsServiceAutoConfiguration;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.mock.mockito.MockBean;
import org.springframework.context.annotation.Configuration;
import org.springframework.context.annotation.Import;
import org.springframework.data.jpa.repository.config.EnableJpaRepositories;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;
import org.springframework.transaction.annotation.Transactional;

import java.math.BigDecimal;
import java.sql.DriverManager;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.util.List;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

@SpringBootTest(classes = FactoryRecallPostgresRepositoryQueryValidationTest.Runtime.class,
        webEnvironment = SpringBootTest.WebEnvironment.NONE, properties = {
        "spring.flyway.enabled=false", "spring.jpa.hibernate.ddl-auto=create",
        "spring.sql.init.mode=never", "spring.jpa.database-platform=org.hibernate.dialect.PostgreSQLDialect",
        "spring.jpa.properties.hibernate.dialect=org.hibernate.dialect.PostgreSQLDialect",
        "spring.jpa.show-sql=false",
        "spring.datasource.driver-class-name=org.postgresql.Driver",
        "spring.datasource.hikari.data-source-properties.stringtype=unspecified",
        "management.endpoint.health.validate-group-membership=false"
})
@EnabledIfEnvironmentVariable(named = "CRETAS_WORKFLOW_PG_VERIFY", matches = "true")
class FactoryRecallPostgresRepositoryQueryValidationTest {
    private static final String FACTORY = "QA-RECALL";
    private static final String OTHER = "QA-RECALL-OTHER";
    private static final String SCHEMA = "recall_" + UUID.randomUUID().toString().replace("-", "");

    @Configuration(proxyBeanMethods = false)
    @EnableAutoConfiguration(exclude = {SecurityAutoConfiguration.class, UserDetailsServiceAutoConfiguration.class})
    @EntityScan("com.cretas.aims.entity")
    @EnableJpaRepositories("com.cretas.aims.repository")
    @Import({FactoryRecallController.class, FactoryRecallService.class, FactoryRecallTraceReader.class})
    static class Runtime { }

    @MockBean private LinkArrayService links;
    @MockBean private TraceabilityService traceability;
    @MockBean private ReturnOrderService returns;
    @MockBean private UnitContractService units;
    @MockBean private FactoryRecallFollowUpService followUp;
    @Autowired private FactoryRecallController controller;
    @Autowired private EntityManager em;
    @Autowired private JdbcTemplate jdbc;
    @Autowired private ProductionBatchRepository productionBatches;

    @BeforeAll
    static void createSchema() throws Exception {
        schemaSql("CREATE SCHEMA " + SCHEMA);
    }

    @AfterAll
    static void dropSchema() throws Exception {
        schemaSql("DROP SCHEMA IF EXISTS " + SCHEMA + " CASCADE");
    }

    @DynamicPropertySource
    static void database(DynamicPropertyRegistry registry) {
        registry.add("spring.datasource.url", FactoryRecallPostgresRepositoryQueryValidationTest::url);
        registry.add("spring.datasource.username", () -> System.getenv("CRETAS_WORKFLOW_PG_USER"));
        registry.add("spring.datasource.password", FactoryRecallPostgresRepositoryQueryValidationTest::password);
        registry.add("spring.datasource.hikari.connection-init-sql", () -> "SET search_path TO " + SCHEMA);
        registry.add("spring.jpa.properties.hibernate.default_schema", () -> SCHEMA);
    }

    @Test
    @Transactional
    void previewUsesPostgresRelationsKeepsDistinctNativeUnitsAndExcludesForeignRows() throws Exception {
        assertThat(jdbc.queryForObject("SELECT version()", String.class)).startsWith("PostgreSQL");
        assertThat(jdbc.queryForObject("SELECT current_schema()", String.class)).isEqualTo(SCHEMA);
        // Keep the fixture focused on recall relations inside this test's disposable schema.
        jdbc.execute("DO $$ DECLARE r record; BEGIN "
                + "FOR r IN SELECT conrelid::regclass AS t, conname FROM pg_constraint "
                + "WHERE contype = 'f' AND connamespace = '" + SCHEMA + "'::regnamespace LOOP "
                + "EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I', r.t, r.conname); END LOOP; END $$");
        ProductionBatch batch = production("PB-42");
        ProductionBatch unrelated = production("PB-43");
        ProductionBatch single = production("PB-SINGLE");
        single.setProductionPlanId("PLAN-SINGLE");
        ProductionBatch foreignProducer = production("PB-FOREIGN");
        foreignProducer.setFactoryId(OTHER);
        foreignProducer.setProductionPlanId("PLAN-SINGLE");
        finished("fg-single", "FG-SINGLE", FACTORY, "kg").setProductionPlanId("PLAN-SINGLE");
        ProductionBatch historical = production("PB-HISTORY");
        historical.setProductionPlanId("PLAN-HISTORY");
        ProductionBatch deletedProducer = production("PB-HISTORY-DELETED");
        deletedProducer.setProductionPlanId("PLAN-HISTORY");
        deletedProducer.setDeletedAt(LocalDateTime.now());
        ProductionBatch wip = production("PB-HISTORY-WIP");
        wip.setProductionPlanId("PLAN-HISTORY");
        wip.setBatchType("CLERK_WIP");
        finished("fg-history", "FG-HISTORY", FACTORY, "kg").setProductionPlanId("PLAN-HISTORY");
        finished("fg-a", "DEMO-OLD-42", FACTORY, "kg");
        finished("fg-b", "FG-PLAN-42", FACTORY, "盒");
        finished("fg-cross", "FOREIGN-42", OTHER, "盒");
        edge(FACTORY, batch, "fg-a");
        edge(FACTORY, batch, "fg-b");
        edge(OTHER, batch, "fg-cross");
        edge(OTHER, unrelated, "fg-cross");
        edge(FACTORY, unrelated, "fg-cross");
        SalesDeliveryItem split = delivery("SO-1", FACTORY, "fg-a", "箱", "6", SalesDeliveryStatus.SHIPPED);
        allocation(split, "fg-a", "2", "箱");
        allocation(split, "fg-b", "4", "箱");
        delivery("SO-2", FACTORY, "fg-b", "盒", "3", SalesDeliveryStatus.DELIVERED);
        delivery("SO-3", OTHER, "fg-b", "盒", "90", SalesDeliveryStatus.SHIPPED);
        delivery("SO-4", FACTORY, "fg-b", "盒", "90", SalesDeliveryStatus.DRAFT);
        em.flush();
        em.clear();

        var producers = productionBatches.findRecallProducerIdentities(FACTORY, "PLAN-HISTORY", List.of("FG-HISTORY"));
        assertThat(producers).extracting(ProductionBatchRepository.RecallProducer::getBatchNumber)
                .containsExactlyInAnyOrder("PB-HISTORY", "PB-HISTORY-DELETED", "PB-HISTORY-WIP");
        assertThat(producers).filteredOn(ProductionBatchRepository.RecallProducer::getEligible)
                .extracting(ProductionBatchRepository.RecallProducer::getBatchNumber).containsExactly("PB-HISTORY");

        var mvc = MockMvcBuilders.standaloneSetup(controller).build();
        mvc.perform(get("/api/mobile/{factoryId}/quality-recalls/preview", FACTORY)
                        .param("batchId", batch.getId().toString()))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.trace.status").value("MATCHED"))
                .andExpect(jsonPath("$.data.trace.finishedBatches.length()").value(2))
                .andExpect(jsonPath("$.data.trace.finishedBatches[0].batchNumber").value("DEMO-OLD-42"))
                .andExpect(jsonPath("$.data.trace.finishedBatches[0].shipments.length()").value(1))
                .andExpect(jsonPath("$.data.trace.finishedBatches[0].shipments[0].quantity").value(2))
                .andExpect(jsonPath("$.data.trace.finishedBatches[0].shipments[0].unit").value("箱"))
                .andExpect(jsonPath("$.data.trace.finishedBatches[1].batchNumber").value("FG-PLAN-42"))
                .andExpect(jsonPath("$.data.trace.finishedBatches[1].shipments.length()").value(2))
                .andExpect(jsonPath("$.data.trace.finishedBatches[1].shipments[0].quantity").value(4))
                .andExpect(jsonPath("$.data.trace.finishedBatches[1].shipments[0].unit").value("箱"))
                .andExpect(jsonPath("$.data.trace.finishedBatches[1].shipments[1].shipmentNumber").value("SO-2"))
                .andExpect(jsonPath("$.data.trace.finishedBatches[1].shipments[1].quantity").value(3))
                .andExpect(jsonPath("$.data.trace.finishedBatches[1].shipmentCoverage").value("INCOMPLETE"))
                .andExpect(jsonPath("$.data.operationBlockedReason").isNotEmpty());
        mvc.perform(get("/api/mobile/{factoryId}/quality-recalls/preview", FACTORY)
                        .param("batchId", unrelated.getId().toString()))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.trace.status").value("UNMATCHED"))
                .andExpect(jsonPath("$.data.trace.reason").value("有生产血缘，但没查到可用的本厂成品批"))
                .andExpect(jsonPath("$.data.trace.remainingInventory").doesNotExist())
                .andExpect(jsonPath("$.data.trace.finishedBatches").isEmpty());
        mvc.perform(get("/api/mobile/{factoryId}/quality-recalls/preview", FACTORY)
                        .param("batchId", single.getId().toString()))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.trace.finishedBatches[0].basis").value("UNIQUE_PLAN"));
        mvc.perform(get("/api/mobile/{factoryId}/quality-recalls/preview", FACTORY)
                        .param("batchId", historical.getId().toString()))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.trace.finishedBatches[0].basis").value("CANDIDATE"));
    }

    private ProductionBatch production(String number) {
        ProductionBatch batch = new ProductionBatch();
        batch.setFactoryId(FACTORY);
        batch.setBatchNumber(number);
        batch.setProductTypeId("SKU-A");
        batch.setProductName("召回测试品");
        batch.setQuantity(BigDecimal.TEN);
        batch.setUnit("kg");
        batch.setStatus(ProductionBatchStatus.COMPLETED);
        em.persist(batch);
        return batch;
    }

    private FinishedGoodsBatch finished(String id, String number, String factory, String unit) {
        FinishedGoodsBatch fg = new FinishedGoodsBatch();
        fg.setId(id);
        fg.setFactoryId(factory);
        fg.setBatchNumber(number);
        fg.setProductTypeId("SKU-A");
        fg.setProducedQuantity(BigDecimal.TEN);
        fg.setShippedQuantity(BigDecimal.ONE);
        fg.setWarehouseId("WH-WKS");
        fg.setStatus(FinishedGoodsBatch.Status.AVAILABLE);
        fg.setUnit(unit);
        em.persist(fg);
        return fg;
    }

    private void edge(String factory, ProductionBatch batch, String fgId) {
        BatchLineageEdge edge = new BatchLineageEdge();
        edge.setFactoryId(factory);
        edge.setEdgeType("PRODUCTION_TO_FINISHED");
        edge.setSourceType("PRODUCTION_BATCH");
        edge.setSourceId(batch.getId().toString());
        edge.setTargetType("FINISHED_BATCH");
        edge.setTargetId(fgId);
        em.persist(edge);
    }

    private SalesDeliveryItem delivery(String number, String factory, String fgId, String unit, String quantity,
                                       SalesDeliveryStatus status) {
        SalesDeliveryRecord delivery = new SalesDeliveryRecord();
        delivery.setId(number);
        delivery.setFactoryId(factory);
        delivery.setDeliveryNumber(number);
        delivery.setDeliveryDate(LocalDate.of(2026, 11, 23));
        delivery.setStatus(status);
        delivery.setShippedBy(1L);
        delivery.setCustomerId("QA-CUSTOMER");
        em.persist(delivery);
        SalesDeliveryItem line = new SalesDeliveryItem();
        line.setDeliveryRecordId(delivery.getId());
        line.setFinishedGoodsBatchId(fgId);
        line.setProductTypeId("SKU-A");
        line.setUnit(unit);
        line.setDeliveredQuantity(new BigDecimal(quantity));
        em.persist(line);
        return line;
    }

    private void allocation(SalesDeliveryItem line, String fgId, String quantity, String unit) {
        SalesDeliveryItemBatchAllocation allocation = new SalesDeliveryItemBatchAllocation();
        allocation.setFactoryId(FACTORY);
        allocation.setDeliveryItemId(line.getId().toString());
        allocation.setFinishedGoodsBatchId(fgId);
        allocation.setBatchNumber(fgId);
        allocation.setAllocatedQty(new BigDecimal(quantity));
        allocation.setUnit(unit);
        em.persist(allocation);
    }

    private static String url() {
        return DisposablePostgresTargetGuard.requireSafeUrl(System.getenv("CRETAS_WORKFLOW_PG_URL"));
    }

    private static String password() {
        return System.getenv().getOrDefault("CRETAS_WORKFLOW_PG_PASSWORD", "");
    }

    private static void schemaSql(String sql) throws Exception {
        try (var connection = DriverManager.getConnection(url(), System.getenv("CRETAS_WORKFLOW_PG_USER"), password());
             var statement = connection.createStatement()) {
            statement.execute(sql);
        }
    }
}
