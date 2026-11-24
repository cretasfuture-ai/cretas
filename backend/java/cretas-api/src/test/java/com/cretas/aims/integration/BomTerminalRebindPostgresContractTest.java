package com.cretas.aims.integration;

import com.cretas.aims.dto.ProductProcessWorkflowDTO;
import com.cretas.aims.dto.ProductProcessWorkflowDTO.Edge;
import com.cretas.aims.dto.ProductProcessWorkflowDTO.Node;
import com.cretas.aims.dto.ProductProcessWorkflowDTO.Position;
import com.cretas.aims.dto.bom.CreateBomRecipeRequest.BomRecipeItemDTO;
import com.cretas.aims.dto.workflow.WorkflowBomSyncPreflightResponse;
import com.cretas.aims.dto.workflow.WorkflowBomSyncPreflightResponse.SyncIssue;
import com.cretas.aims.dto.workflow.WorkflowUnitValidationResult;
import com.cretas.aims.entity.Factory;
import com.cretas.aims.entity.ProductType;
import com.cretas.aims.entity.RawMaterialType;
import com.cretas.aims.entity.User;
import com.cretas.aims.entity.bom.BomRecipe;
import com.cretas.aims.entity.bom.BomRecipeItem;
import com.cretas.aims.entity.bom.BomSeasoningItem;
import com.cretas.aims.exception.BusinessException;
import com.cretas.aims.repository.FactoryRepository;
import com.cretas.aims.repository.ProductTypeRepository;
import com.cretas.aims.repository.RawMaterialTypeRepository;
import com.cretas.aims.repository.UserRepository;
import com.cretas.aims.repository.bom.BomRecipeItemRepository;
import com.cretas.aims.repository.bom.BomRecipeRepository;
import com.cretas.aims.repository.bom.BomSeasoningItemRepository;
import com.cretas.aims.service.ProductProcessWorkflowService;
import com.cretas.aims.service.ProductionPlanService;
import com.cretas.aims.service.bom.BomRecipeService;
import com.cretas.aims.service.bom.BomWorkflowRevisionService;
import com.cretas.aims.service.bom.NestedBomCostService;
import com.cretas.aims.service.bom.WorkflowBomSynchronizationService;
import com.cretas.aims.service.bom.impl.BomItemSubstituteServiceImpl;
import com.cretas.aims.service.bom.impl.BomRecipeServiceImpl;
import com.cretas.aims.service.bom.impl.BomSeasoningWorkspaceServiceImpl;
import com.cretas.aims.service.bom.impl.BomVersionServiceImpl;
import com.cretas.aims.service.bom.impl.BomYieldEstimateServiceImpl;
import com.cretas.aims.service.datacenter.OperationLogService;
import com.cretas.aims.service.impl.ProductProcessWorkflowServiceImpl;
import com.cretas.aims.service.material.MaterialReferenceWriteGuard;
import com.cretas.aims.service.processsecret.ProcessSecretAccessService;
import com.cretas.aims.service.processsecret.ProcessSecretRecipeGuard;
import com.cretas.aims.service.unit.CanonicalUnit;
import com.cretas.aims.service.unit.UnitContractService;
import com.cretas.aims.service.unit.UnitDimension;
import com.cretas.aims.service.unit.UnitNormalizationResult;
import com.cretas.aims.service.uom.MaterialUomConverter;
import com.cretas.aims.service.validation.ProductConfigurationReadinessService;
import com.cretas.aims.service.validation.ProductProcessWorkflowCatalogValidator;
import com.cretas.aims.service.validation.ProductProcessWorkflowCompletenessChecker;
import com.cretas.aims.service.validation.ProductProcessWorkflowUnitValidator;
import com.cretas.aims.service.validation.ProductProcessWorkflowValidator;
import com.cretas.aims.service.workflow.ProductProcessWorkflowActivationService;
import com.cretas.aims.service.workflow.ProductWorkflowResolutionService;
import com.cretas.aims.service.workflow.WorkflowRevisionSnapshotService;
import com.cretas.aims.service.yield.YieldReportService;
import org.junit.jupiter.api.BeforeEach;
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
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;

import java.math.BigDecimal;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.when;

@SpringBootTest(classes = BomTerminalRebindPostgresContractTest.Runtime.class,
        webEnvironment = SpringBootTest.WebEnvironment.NONE, properties = {
        "spring.flyway.enabled=false", "spring.jpa.hibernate.ddl-auto=create-drop",
        "spring.sql.init.mode=never", "spring.jpa.show-sql=false",
        "spring.jpa.properties.hibernate.dialect=org.hibernate.dialect.PostgreSQLDialect",
        "management.endpoint.health.validate-group-membership=false",
        "spring.datasource.hikari.data-source-properties.stringtype=unspecified"
})
@EnabledIfEnvironmentVariable(named = "CRETAS_WORKFLOW_PG_VERIFY", matches = "true")
class BomTerminalRebindPostgresContractTest {

    @Configuration(proxyBeanMethods = false)
    @EnableAutoConfiguration(exclude = {SecurityAutoConfiguration.class, UserDetailsServiceAutoConfiguration.class})
    @EntityScan("com.cretas.aims.entity")
    @EnableJpaRepositories("com.cretas.aims.repository")
    @Import({BomRecipeServiceImpl.class, BomSeasoningWorkspaceServiceImpl.class,
            BomItemSubstituteServiceImpl.class, BomYieldEstimateServiceImpl.class, BomVersionServiceImpl.class,
            ProcessSecretRecipeGuard.class, BomWorkflowRevisionService.class, ProductProcessWorkflowServiceImpl.class,
            WorkflowRevisionSnapshotService.class, ProductProcessWorkflowValidator.class,
            MaterialReferenceWriteGuard.class, WorkflowBomSynchronizationService.class})
    static class Runtime { }

    @DynamicPropertySource
    static void database(DynamicPropertyRegistry registry) {
        String url = DisposablePostgresTargetGuard.requireSafeUrl(System.getenv("CRETAS_WORKFLOW_PG_URL"));
        registry.add("spring.datasource.url", () -> url);
        registry.add("spring.datasource.username", () -> System.getenv("CRETAS_WORKFLOW_PG_USER"));
        registry.add("spring.datasource.password", () -> System.getenv().getOrDefault("CRETAS_WORKFLOW_PG_PASSWORD", ""));
        registry.add("spring.datasource.driver-class-name", () -> "org.postgresql.Driver");
        registry.add("spring.jpa.database-platform", () -> "org.hibernate.dialect.PostgreSQLDialect");
    }

    @MockBean ProcessSecretAccessService accessService;
    @MockBean NestedBomCostService nestedBomCostService;
    @MockBean MaterialUomConverter materialUomConverter;
    @MockBean UnitContractService unitContractService;
    @MockBean ProductConfigurationReadinessService readinessService;
    @MockBean YieldReportService yieldReportService;
    @MockBean ProductWorkflowResolutionService workflowResolutionService;
    @MockBean ProductProcessWorkflowCompletenessChecker completeness;
    @MockBean OperationLogService operationLog;
    @MockBean ProductionPlanService planService;
    @MockBean ProductProcessWorkflowCatalogValidator catalogValidator;
    @MockBean ProductProcessWorkflowUnitValidator unitValidator;
    @MockBean ProductProcessWorkflowActivationService activation;

    @Autowired ProductProcessWorkflowService workflows;
    @Autowired BomRecipeService recipes;
    @Autowired FactoryRepository factories;
    @Autowired ProductTypeRepository products;
    @Autowired RawMaterialTypeRepository materials;
    @Autowired UserRepository users;
    @Autowired BomRecipeRepository recipeRepository;
    @Autowired BomRecipeItemRepository itemRepository;
    @Autowired BomSeasoningItemRepository seasonings;

    private String factory;
    private String product;
    private String material;
    private String packaging;
    private Long operator;

    @BeforeEach
    void fixtures() {
        factory = "BR-" + UUID.randomUUID().toString().substring(0, 8);
        product = "FG-" + factory;
        material = "RAW-" + factory;
        packaging = "PACK-" + factory;

        Factory tenant = new Factory();
        tenant.setId(factory);
        tenant.setName(factory);
        factories.saveAndFlush(tenant);
        User user = new User();
        user.setFactoryId(factory);
        user.setUsername(factory);
        user.setPasswordHash("unused-test-fixture");
        operator = users.saveAndFlush(user).getId();
        saveProduct(product);
        saveMaterial(material, "RAW_MATERIAL", "kg");
        saveMaterial(packaging, "PACKAGING", "个");

        when(unitValidator.validate(anyString(), any()))
                .thenReturn(new WorkflowUnitValidationResult(List.of(), List.of()));
        when(unitContractService.normalize(anyString(), anyString())).thenAnswer(invocation -> {
            String unit = invocation.getArgument(1);
            UnitDimension dimension = "kg".equals(unit) ? UnitDimension.MASS : UnitDimension.PACKAGE;
            return new UnitNormalizationResult(unit, unit,
                    new CanonicalUnit(unit, dimension, unit, BigDecimal.ONE, unit, 6));
        });
        when(unitContractService.areEquivalent(anyString(), anyString(), anyString()))
                .thenAnswer(invocation -> invocation.getArgument(1).equals(invocation.getArgument(2)));
        when(materialUomConverter.isWriteUnitCompatible(anyString(), anyString())).thenReturn(true);
    }

    @Test
    void publishesRekeyedOutputAndKeepsHistoricalCostTargets() {
        BomRecipe original = publishFirstBom(true);

        ProductProcessWorkflowDTO edited = saveGraph(
                Map.of("material:finished:-8", product), "process:new", "WP-" + factory);
        assertThat(workflows.getEditorDefinition(factory, product).orElseThrow().getNodes())
                .extracting(Node::getId).contains("material:finished:-8").doesNotContain("m:fg");
        ProductProcessWorkflowDTO published = publish(edited, "rekey");

        BomRecipe current = currentBom();
        assertThat(current.getId()).isNotEqualTo(original.getId());
        assertThat(current.getWorkflowRevisionId()).isEqualTo(published.getRevisionId());
        assertThat(current.getTargetTerminalNodeId()).isEqualTo("material:finished:-8");
        assertThat(packagingRow(current).getCostScopeKey()).isEqualTo("material:finished:-8");
        assertThat(seasoningRow(current).getCostScopeKey()).isEqualTo("material:finished:-8");
        assertThat(seasoningRow(current).getWorkflowProcessNodeId()).isEqualTo("process:new");
        BomRecipe historical = recipeRepository.findById(original.getId()).orElseThrow();
        assertThat(historical.getWorkflowRevisionId()).isEqualTo(original.getWorkflowRevisionId());
        assertThat(historical.getTargetTerminalNodeId()).isEqualTo("m:fg");
        assertThat(packagingRow(historical).getCostScopeKey()).isEqualTo("m:fg");
        assertThat(seasoningRow(historical).getCostScopeKey()).isEqualTo("m:fg");
        assertThat(seasoningRow(historical).getWorkflowProcessNodeId()).isEqualTo("p:1");
    }

    @Test
    void refusesToAttachSeasoningToAnUnrelatedProcessWithTheSameOutput() {
        BomRecipe original = publishFirstBom(true);
        ProductProcessWorkflowDTO draft = saveGraph(Map.of("new:fg", product), "process:new", "OTHER-" + factory);

        BusinessException error = assertThrows(BusinessException.class, () -> publish(draft, "replaced-process"));
        assertThat(error.getCode()).isEqualTo(409);
        assertThat(error.getErrorCode()).isEqualTo("BOM_COST_SCOPE_TARGET_INVALID");
        assertOriginalRemainsCurrent(original);
        assertThat(seasoningRow(original).getWorkflowProcessNodeId()).isEqualTo("p:1");
    }

    @Test
    void rejectsTwoTerminalsForTheSameSku() {
        BomRecipe original = publishFirstBom();
        ProductProcessWorkflowDTO draft = saveGraph(Map.of("new:fg:1", product, "new:fg:2", product));

        BusinessException error = assertThrows(BusinessException.class, () -> publish(draft, "duplicate"));
        assertThat(error.getCode()).isEqualTo(409);
        assertThat(error.getErrorCode()).isIn("BOM_WORKFLOW_TARGET_OUTPUT_DUPLICATE", "BOM_WORKFLOW_TARGET_TERMINAL_INVALID",
                "BOM_WORKFLOW_TARGET_TERMINAL_AMBIGUOUS", "PRODUCT_PROCESS_WORKFLOW_TARGET_AMBIGUOUS");
        assertOriginalRemainsCurrent(original);
    }

    @Test
    void rejectsWorkflowWithoutTheOriginalOutputSku() {
        BomRecipe original = publishFirstBom();
        String other = product + "-OTHER";
        saveProduct(other);
        ProductProcessWorkflowDTO draft = saveGraph(Map.of("new:fg", other));

        WorkflowBomSyncPreflightResponse preflight = workflows.bomSyncPreflight(factory, product);
        assertThat(preflight.getClassification()).isEqualTo(WorkflowBomSyncPreflightResponse.Classification.CONFLICT);
        assertThat(preflight.getConflicts()).extracting(SyncIssue::getCode).containsExactly("BOM_FAMILY_OUTPUT_REMOVED");
        BusinessException error = assertThrows(BusinessException.class, () -> publish(draft, "missing"));
        assertThat(error.getCode()).isEqualTo(409);
        assertThat(error.getErrorCode()).isEqualTo("WORKFLOW_BOM_SYNC_CONFLICT");
        assertOriginalRemainsCurrent(original);
    }

    private BomRecipe publishFirstBom() {
        return publishFirstBom(false);
    }

    private BomRecipe publishFirstBom(boolean withSeasoning) {
        ProductProcessWorkflowDTO first = saveGraph(Map.of("m:fg", product));
        BomRecipe initial = recipes.ensureDraft(factory, product, first.getRevisionId());
        for (BomRecipeItem row : itemRepository.findByRecipeIdOrderBySortOrderAsc(initial.getId())) {
            row.setStandardQuantity(BigDecimal.ONE);
            row.setNaturalQuantity(BigDecimal.ONE);
            row.setUnitPrice(BigDecimal.ONE);
            row.setQuantityToPriceFactor(BigDecimal.ONE);
            row.setYieldRate(new BigDecimal("100.00"));
            itemRepository.saveAndFlush(row);
        }
        BomRecipeItemDTO request = new BomRecipeItemDTO();
        request.setMaterialTypeId(packaging);
        request.setMaterialCategory("PACKAGING");
        request.setUnit("个");
        request.setStandardQuantity(BigDecimal.ONE);
        request.setNaturalQuantity(BigDecimal.ONE);
        request.setPackagingRole("PRIMARY_CONTAINER");
        request.setSortOrder(1);
        assertThat(recipes.addItem(factory, initial.getId(), request).getCostScopeKey()).isEqualTo("m:fg");
        if (withSeasoning) {
            BomSeasoningItem seasoning = new BomSeasoningItem();
            seasoning.setFactoryId(factory);
            seasoning.setRecipeId(initial.getId());
            seasoning.setSection(BomSeasoningItem.SECTION_COOKING);
            seasoning.setName("调味料");
            seasoning.setDosagePerKgG(BigDecimal.ONE);
            seasoning.setPriceSource1(BigDecimal.ONE);
            seasoning.setWorkProcessId("WP-" + factory);
            seasoning.setWorkflowProcessNodeId("p:1");
            seasoning.setCostScope("SHARED");
            seasoning.setCostScopeKey("m:fg");
            seasonings.saveAndFlush(seasoning);
        }
        ProductProcessWorkflowDTO published = publish(first, "initial");
        BomRecipe active = currentBom();
        assertThat(active.getWorkflowRevisionId()).isEqualTo(published.getRevisionId());
        return active;
    }

    private ProductProcessWorkflowDTO saveGraph(Map<String, String> terminals) {
        return saveGraph(terminals, "p:1", "WP-" + factory);
    }

    private ProductProcessWorkflowDTO saveGraph(Map<String, String> terminals, String processNodeId, String workProcessId) {
        ProductProcessWorkflowDTO graph = workflows.getEditorDefinition(factory, product)
                .orElseGet(ProductProcessWorkflowDTO::new);
        graph.setFactoryId(factory);
        graph.setProductTypeId(product);
        graph.setSchemaVersion(1);
        List<Node> nodes = new ArrayList<>();
        List<Edge> edges = new ArrayList<>();
        List<Map<String, Object>> ports = new ArrayList<>();
        nodes.add(node("m:raw", "RAW_MATERIAL", Map.of("skuId", material, "baseUnit", "kg", "bound", true)));
        ports.add(Map.of("id", "in", "direction", "INPUT", "materialNodeId", "m:raw",
                "materialKind", "RAW_MATERIAL", "unit", "kg", "ordinal", 0, "skuId", material));
        edges.add(new Edge("edge-in", "m:raw", "output", processNodeId, "in"));
        int ordinal = 0;
        for (Map.Entry<String, String> terminal : terminals.entrySet().stream().sorted(Map.Entry.comparingByKey()).toList()) {
            String outputPort = "out:" + ordinal;
            nodes.add(node(terminal.getKey(), "FINISHED_GOOD",
                    Map.of("skuId", terminal.getValue(), "baseUnit", "kg", "bound", true)));
            ports.add(Map.of("id", outputPort, "direction", "OUTPUT", "materialNodeId", terminal.getKey(),
                    "materialKind", "FINISHED_GOOD", "unit", "kg", "ordinal", ordinal,
                    "skuId", terminal.getValue(), "outputRole", ordinal == 0 ? "MAIN" : "CO_PRODUCT",
                    "costAllocationRatio", terminals.size() == 1 ? 100 : 50));
            edges.add(new Edge("edge-" + outputPort, processNodeId, outputPort, terminal.getKey(), "input"));
            ordinal++;
        }
        nodes.add(node(processNodeId, "PROCESS", Map.of("workProcessId", workProcessId, "processName", "包装",
                "ports", ports, "inputUnit", "kg", "outputUnit", "kg", "reportingRequired", true,
                "reportingSelectionMode", "DESIGNED_IO", "conversionRule", Map.of("mode", "ACTUAL_WEIGHT"))));
        graph.setNodes(nodes);
        graph.setEdges(edges);
        return workflows.saveDraft(factory, product, graph);
    }

    private Node node(String id, String kind, Map<String, Object> data) {
        return new Node(id, kind, new Position(0D, 0D), new LinkedHashMap<>(data));
    }

    private ProductProcessWorkflowDTO publish(ProductProcessWorkflowDTO draft, String operation) {
        return workflows.publishAndActivate(factory, product, draft.getLockVersion(), factory + "-" + operation,
                draft.getRevisionId(), draft.getRevisionHash(), draft.getVersion(), operator).getWorkflow();
    }

    private BomRecipe currentBom() {
        return recipeRepository.findByFactoryIdAndProductTypeIdAndIsCurrentTrue(factory, product).orElseThrow();
    }

    private BomRecipeItem packagingRow(BomRecipe recipe) {
        return itemRepository.findByRecipeIdOrderBySortOrderAsc(recipe.getId()).stream()
                .filter(row -> "PACKAGING".equals(row.getMaterialCategory())).findFirst().orElseThrow();
    }

    private BomSeasoningItem seasoningRow(BomRecipe recipe) {
        return seasonings.findByRecipeIdOrderBySeqAsc(recipe.getId()).getFirst();
    }

    private void assertOriginalRemainsCurrent(BomRecipe original) {
        BomRecipe current = currentBom();
        assertThat(current.getId()).isEqualTo(original.getId());
        assertThat(current.getWorkflowRevisionId()).isEqualTo(original.getWorkflowRevisionId());
        assertThat(packagingRow(current).getCostScopeKey()).isEqualTo("m:fg");
    }

    private void saveProduct(String id) {
        ProductType sku = new ProductType();
        sku.setId(id);
        sku.setFactoryId(factory);
        sku.setCode(id);
        sku.setName(id);
        sku.setUnit("kg");
        sku.setGramsPerUnit(new BigDecimal("1000"));
        sku.setIsActive(true);
        products.saveAndFlush(sku);
    }

    private void saveMaterial(String id, String category, String unit) {
        RawMaterialType row = new RawMaterialType();
        row.setId(id);
        row.setFactoryId(factory);
        row.setCode(id);
        row.setName(id);
        row.setCategory(category);
        row.setUnit(unit);
        row.setIsActive(true);
        row.setCreatedBy(operator);
        row.setUnitPrice(BigDecimal.ONE);
        materials.saveAndFlush(row);
    }
}
