package com.cretas.aims.integration;

import com.cretas.aims.ai.client.DashScopeClient;
import com.cretas.aims.ai.tool.AbstractBusinessTool;
import com.cretas.aims.ai.tool.ToolRbacEnforcer;
import com.cretas.aims.ai.tool.ToolRbacGuard;
import com.cretas.aims.ai.tool.ToolRegistry;
import com.cretas.aims.ai.tool.WriteGuardService;
import com.cretas.aims.ai.tool.impl.finance.FinanceStatsTool;
import com.cretas.aims.ai.tool.impl.report.ReportFinanceTool;
import com.cretas.aims.ai.tool.impl.report.ReportPaymentStatusTool;
import com.cretas.aims.ai.tool.impl.sales.PaymentStatusTool;
import com.cretas.aims.config.PermissionInterceptor;
import com.cretas.aims.controller.ReportController;
import com.cretas.aims.controller.finance.ArApController;
import com.cretas.aims.dto.ai.IntentExecuteRequest;
import com.cretas.aims.dto.ai.IntentExecuteResponse;
import com.cretas.aims.entity.User;
import com.cretas.aims.entity.calibration.ToolCallCache;
import com.cretas.aims.entity.config.AIIntentConfig;
import com.cretas.aims.entity.config.FactoryModuleConfig;
import com.cretas.aims.entity.enums.ArApApprovalStatus;
import com.cretas.aims.entity.enums.ArApTransactionType;
import com.cretas.aims.entity.enums.CounterpartyType;
import com.cretas.aims.entity.finance.ArApTransaction;
import com.cretas.aims.i18n.RequestLocaleContext;
import com.cretas.aims.repository.*;
import com.cretas.aims.repository.calibration.ToolCallCacheRepository;
import com.cretas.aims.repository.config.FactoryModuleConfigRepository;
import com.cretas.aims.repository.finance.ArApTransactionRepository;
import com.cretas.aims.repository.inventory.SalesOrderRepository;
import com.cretas.aims.security.AuthenticatedActor;
import com.cretas.aims.security.AuthenticatedActorType;
import com.cretas.aims.security.BusinessRowScope;
import com.cretas.aims.security.DataScopeResolver;
import com.cretas.aims.security.PriceFieldResponseAdvice;
import com.cretas.aims.security.PriceVisibility;
import com.cretas.aims.service.ReportService;
import com.cretas.aims.service.AIIntentService;
import com.cretas.aims.service.execution.BusinessTypeGate;
import com.cretas.aims.service.calibration.CorrectionAgentService;
import com.cretas.aims.service.calibration.ExternalVerifierService;
import com.cretas.aims.service.calibration.SelfCorrectionService;
import com.cretas.aims.service.calibration.ToolResultValidatorService;
import com.cretas.aims.service.calibration.impl.ToolCallRedundancyServiceImpl;
import com.cretas.aims.service.execution.IntentTurnSharedSteps;
import com.cretas.aims.service.execution.SseStreamingService;
import com.cretas.aims.service.execution.ToolDispatchService;
import com.cretas.aims.service.finance.FinanceRowScopeQuery;
import com.cretas.aims.service.finance.FinancePaymentReferenceLock;
import com.cretas.aims.service.finance.impl.ArApServiceImpl;
import com.cretas.aims.service.impl.PermissionServiceImpl;
import com.cretas.aims.service.impl.ReportServiceImpl;
import com.cretas.aims.service.impl.ResultFormatterServiceImpl;
import com.cretas.aims.service.report.ArApReportProjection;
import com.cretas.aims.service.report.impl.ProductionReportServiceImpl;
import com.cretas.aims.service.report.impl.ReportExportServiceImpl;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.servlet.http.HttpServletRequest;
import org.apache.poi.ss.usermodel.DataFormatter;
import org.apache.poi.ss.usermodel.WorkbookFactory;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.autoconfigure.EnableAutoConfiguration;
import org.springframework.boot.autoconfigure.domain.EntityScan;
import org.springframework.boot.autoconfigure.orm.jpa.HibernatePropertiesCustomizer;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.ComponentScan.Filter;
import org.springframework.context.annotation.Configuration;
import org.springframework.context.annotation.FilterType;
import org.springframework.context.annotation.Import;
import org.springframework.data.jpa.repository.config.EnableJpaRepositories;
import org.springframework.http.converter.json.MappingJackson2HttpMessageConverter;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.servlet.mvc.method.annotation.SseEmitter;

import java.math.BigDecimal;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.sql.DriverManager;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.asyncDispatch;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.request;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;
import static org.springframework.test.web.servlet.setup.MockMvcBuilders.standaloneSetup;

/** Real ledger, permission configuration, cache, HTTP advice and streamed finalization on isolated PostgreSQL. */
@SpringBootTest(classes = ArApAmountScopePostgresContractTest.Runtime.class,
        webEnvironment = SpringBootTest.WebEnvironment.NONE,
        properties = {"spring.flyway.enabled=false", "spring.jpa.hibernate.ddl-auto=create",
                "spring.sql.init.mode=never", "spring.jpa.database-platform=org.hibernate.dialect.PostgreSQLDialect",
                "spring.jpa.properties.hibernate.dialect=org.hibernate.dialect.PostgreSQLDialect",
                "spring.jpa.show-sql=false", "management.endpoint.health.validate-group-membership=false"})
@ActiveProfiles("test")
@EnabledIfEnvironmentVariable(named = "CRETAS_WORKFLOW_PG_VERIFY", matches = "true")
class ArApAmountScopePostgresContractTest {
    private static final String SCHEMA = "arap_amount_" + UUID.randomUUID().toString().replace("-", "");
    private static final String FACTORY = "F-ARAP";
    private static final LocalDate TODAY = LocalDate.now();
    private static final String DENIED = "没有查看往来金额的权限";
    private static final Map<String, String> AMOUNTS = Map.of("accountsReceivable", "12302.11",
            "accountsPayable", "5378.30", "customerPrepayments", "43.56", "supplierPrepayments", "54.89");
    private static final Set<String> TABLES = Set.of("users", "role_definitions", "ar_ap_transactions",
            "factory_module_configs", "platform_role_permissions", "tool_call_cache", "tool_call_records");

    @Configuration(proxyBeanMethods = false)
    @EnableAutoConfiguration
    @EntityScan("com.cretas.aims.entity")
    @EnableJpaRepositories(basePackages = "com.cretas.aims.repository", includeFilters = @Filter(
            type = FilterType.REGEX, pattern = ".*\\.(UserRepository|RoleDefinitionRepository|ArApTransactionRepository"
            + "|FactoryModuleConfigRepository|PlatformRolePermissionRepository|ToolCallCacheRepository|ToolCallRecordRepository)"))
    @Import({PermissionServiceImpl.class, PriceVisibility.class, PriceFieldResponseAdvice.class,
            ArApReportProjection.class, ArApServiceImpl.class, FinanceRowScopeQuery.class,
            FinancePaymentReferenceLock.class,
            BusinessRowScope.class, DataScopeResolver.class, ToolCallRedundancyServiceImpl.class,
            ToolRbacGuard.class, ToolRbacEnforcer.class, PermissionInterceptor.class})
    static class Runtime {
        @Bean HibernatePropertiesCustomizer narrowSchema() {
            return FactoryShortageConfigPostgresContractTest.Runtime.createOnly(TABLES);
        }
        @Bean CustomerRepository customers() { return mock(CustomerRepository.class); }
        @Bean SupplierRepository suppliers() { return mock(SupplierRepository.class); }
        @Bean com.cretas.aims.repository.inventory.SalesOrderRepository salesOrders() {
            return mock(com.cretas.aims.repository.inventory.SalesOrderRepository.class);
        }
        @Bean com.cretas.aims.repository.inventory.PurchaseOrderRepository purchaseOrders() {
            return mock(com.cretas.aims.repository.inventory.PurchaseOrderRepository.class);
        }
        @Bean com.cretas.aims.repository.inventory.SalesDeliveryRecordRepository deliveries() {
            return mock(com.cretas.aims.repository.inventory.SalesDeliveryRecordRepository.class);
        }
        @Bean com.cretas.aims.repository.inventory.PurchaseReceiveRecordRepository receives() {
            return mock(com.cretas.aims.repository.inventory.PurchaseReceiveRecordRepository.class);
        }
        @Bean com.cretas.aims.repository.inventory.ReturnOrderRepository returns() {
            return mock(com.cretas.aims.repository.inventory.ReturnOrderRepository.class);
        }
        @Bean com.cretas.aims.repository.finance.ArApPaymentAllocationRepository allocations() {
            return mock(com.cretas.aims.repository.finance.ArApPaymentAllocationRepository.class);
        }
        @Bean com.cretas.aims.repository.inventory.PaymentRequestRepository requests() {
            return mock(com.cretas.aims.repository.inventory.PaymentRequestRepository.class);
        }
    }

    @DynamicPropertySource
    static void configureDatabase(DynamicPropertyRegistry registry) throws Exception {
        schemaSql("CREATE SCHEMA " + SCHEMA);
        registry.add("spring.datasource.url", () -> pgUrl()
                + "?currentSchema=" + SCHEMA + "&stringtype=unspecified");
        registry.add("spring.datasource.username", () -> System.getenv("CRETAS_WORKFLOW_PG_USER"));
        registry.add("spring.datasource.password", ArApAmountScopePostgresContractTest::pgPassword);
        registry.add("spring.datasource.driver-class-name", () -> "org.postgresql.Driver");
    }

    @AfterAll
    static void dropSchema() throws Exception { schemaSql("DROP SCHEMA IF EXISTS " + SCHEMA + " CASCADE"); }

    private static void schemaSql(String sql) throws Exception {
        try (var connection = DriverManager.getConnection(pgUrl(), System.getenv("CRETAS_WORKFLOW_PG_USER"), pgPassword());
             var statement = connection.createStatement()) {
            statement.execute(sql);
        }
    }

    private static String pgUrl() {
        return DisposablePostgresTargetGuard.requireSafeUrl(System.getenv("CRETAS_WORKFLOW_PG_URL"));
    }

    private static String pgPassword() { return System.getenv().getOrDefault("CRETAS_WORKFLOW_PG_PASSWORD", ""); }

    @Autowired private JdbcTemplate jdbc;
    @Autowired private UserRepository users;
    @Autowired private FactoryModuleConfigRepository configs;
    @Autowired private PermissionServiceImpl permissions;
    @Autowired private PermissionInterceptor permissionInterceptor;
    @Autowired private ArApServiceImpl ledger;
    @Autowired private ArApTransactionRepository ledgerRows;
    @Autowired private ArApReportProjection projection;
    @Autowired private PriceFieldResponseAdvice advice;
    @Autowired private ToolRbacEnforcer toolRbac;
    @Autowired private ToolCallRedundancyServiceImpl redundancy;
    @Autowired private ToolCallCacheRepository cacheRows;
    @Autowired private ObjectMapper mapper;
    private AuthenticatedActor finance;
    private AuthenticatedActor priceHidden;
    private AuthenticatedActor platform;
    private FactoryModuleConfig grants;
    private MockMvc http;
    private ReportService reports;
    private ResultFormatterServiceImpl formatter;
    private ToolDispatchService dispatch;
    private ToolRegistry registry;

    @BeforeEach
    void seed() throws Exception {
        try (var connection = DriverManager.getConnection(pgUrl(), System.getenv("CRETAS_WORKFLOW_PG_USER"), pgPassword());
             var statement = connection.createStatement()) {
            connection.setSchema(SCHEMA);
            if (!connection.getMetaData().getTables(null, SCHEMA, "sales_orders", null).next()) {
                FinanceScopePostgresContractTest.createOwnershipSourceTables(statement);
            }
        }
        jdbc.execute("CREATE TABLE IF NOT EXISTS factory_role_data_scopes (factory_id varchar, role_code varchar, data_scope varchar)");
        jdbc.execute("DELETE FROM factory_role_data_scopes");
        for (String table : List.of("tool_call_cache", "tool_call_records", "ar_ap_transactions", "users", "factory_module_configs")) {
            jdbc.execute("DELETE FROM " + table);
        }
        finance = user("finance_manager");
        priceHidden = user("viewer");
        platform = new AuthenticatedActor(AuthenticatedActorType.PLATFORM_ADMIN, priceHidden.id(), null, "platform_admin");
        grants = configs.save(FactoryModuleConfig.builder().factoryId(FACTORY).moduleCode("finance").build());
        setFinanceLevel("rw");
        addLedger(FACTORY, "ar", "CUSTOMER", "AR_INVOICE", "12345.67");
        addLedger(FACTORY, "ap", "SUPPLIER", "AP_INVOICE", "5433.19");
        addLedger(FACTORY, "ar-advance", "CUSTOMER", "AR_PAYMENT", "43.56");
        addLedger(FACTORY, "ap-advance", "SUPPLIER", "AP_PAYMENT", "54.89");
        addLedger("OTHER", "other-tenant", "CUSTOMER", "AR_INVOICE", "998877.66");

        ShipmentRecordRepository shipments = mock(ShipmentRecordRepository.class);
        when(shipments.calculateTotalRevenue(anyString(), org.mockito.ArgumentMatchers.any(), org.mockito.ArgumentMatchers.any()))
                .thenReturn(new BigDecimal("710.15"));
        ProductionReportServiceImpl production = new ProductionReportServiceImpl(
                mock(ProductionPlanRepository.class), mock(MaterialBatchRepository.class), users,
                mock(EquipmentRepository.class), mock(SupplierRepository.class), mock(CustomerRepository.class),
                null, null, mock(ProductionBatchRepository.class), mock(QualityInspectionRepository.class),
                shipments, mock(TimeClockRecordRepository.class), mock(ReworkRecordRepository.class),
                mock(SalesOrderRepository.class), mock(ProductionLineRepository.class), mock(FactorySettingsRepository.class));
        ReflectionTestUtils.setField(production, "arApReportProjection", projection);
        ReportExportServiceImpl exports = new ReportExportServiceImpl(production, null, null, null, null, null, null);
        reports = new ReportServiceImpl(null, exports, production, null, null);
        http = standaloneSetup(new ReportController(reports, null, null, null, null),
                new ArApController(ledger, mapper, null, null, null))
                .setControllerAdvice(advice)
                .setMessageConverters(new MappingJackson2HttpMessageConverter(mapper))
                .addInterceptors(permissionInterceptor)
                .build();
        formatter = new ResultFormatterServiceImpl();
        ReflectionTestUtils.setField(formatter, "priceView", advice);
        registry = mock(ToolRegistry.class);
        when(registry.isToolEnabledForFactory(anyString(), anyString())).thenReturn(true);
        dispatch = new ToolDispatchService(registry, mapper, mock(DashScopeClient.class), redundancy,
                mock(SelfCorrectionService.class), mock(CorrectionAgentService.class), mock(ExternalVerifierService.class),
                mock(ToolResultValidatorService.class), null);
        ReflectionTestUtils.setField(dispatch, "toolRbacEnforcer", toolRbac);
        ReflectionTestUtils.setField(dispatch, "writeGuardService", new WriteGuardService());
    }

    @Test
    void jsonAndCustomReportsUsePagePolicyAndPreserveOperatingReceipts() throws Exception {
        for (AuthenticatedActor actor : List.of(finance, priceHidden, platform)) {
            boolean visible = actor != priceHidden;
            JsonNode report = getData(actor, "reports/finance");
            assertBalances(report, visible);
            if (actor == finance) {
                JsonNode overview = getData(actor, "finance/overview");
                assertThat(report.get("accountsReceivable")).isEqualTo(overview.get("totalReceivable"));
                assertThat(report.get("accountsPayable")).isEqualTo(overview.get("totalPayable"));
            } else if (actor == priceHidden) {
                JsonNode overview = getData(actor, "finance/overview");
                assertThat(overview.get("totalReceivable").isNull()).isTrue();
            }
            if (actor == finance) {
                assertThat(report.get("totalRevenue").decimalValue()).isEqualByComparingTo("710.15");
            } else if (actor == priceHidden) {
                assertThat(report.get("totalRevenue").isNull()).isTrue();
            }
            JsonNode response = mapper.readTree(http.perform(post("/api/mobile/{factoryId}/reports/custom", FACTORY)
                            .requestAttr(AuthenticatedActor.REQUEST_ATTRIBUTE, actor).requestAttr("userId", actor.id())
                            .contentType("application/json").content("{\"reportType\":\"finance\"}"))
                    .andExpect(status().isOk()).andReturn().getResponse().getContentAsString(StandardCharsets.UTF_8));
            assertBalances(response.path("data").path("data"), visible);
        }
        setFinanceLevel("r");
        JsonNode readOnlyFinance = getData(finance, "reports/finance");
        assertBalances(readOnlyFinance, true);
        assertThat(readOnlyFinance.get("totalRevenue").isNull()).isTrue();
        // Same account retains report entry via the original price grant but loses the finance page grant.
        setFinanceLevel("-");
        assertBalances(getData(finance, "reports/finance"), false);
    }

    @Test
    void monthlyYearlyAndExcelKeepTheProjection() throws Exception {
        for (AuthenticatedActor actor : List.of(finance, priceHidden)) {
            try (var actorScope = AuthenticatedActor.trustedAsyncScope(actor)) {
                boolean visible = actor == finance;
                JsonNode month = mapper.valueToTree(reports.getMonthlyReport(FACTORY, TODAY.getYear(), TODAY.getMonthValue()));
                assertBalances(month.path("finance"), visible);
                JsonNode year = mapper.valueToTree(reports.getYearlyReport(FACTORY, TODAY.getYear()));
                assertBalances(year.path("yearFinance"), visible);
                year.path("monthlyTrend").forEach(period -> assertBalances(period.path("finance"), visible));
                String workbook = workbookText(reports.exportReportToExcel(FACTORY, "finance", Map.of()));
                if (visible) {
                    AMOUNTS.forEach((key, amount) -> assertThat(workbook).contains(key, amount));
                } else {
                    assertThat(workbook).contains(DENIED);
                    AMOUNTS.forEach((key, amount) -> assertThat(workbook).doesNotContain(key, amount));
                }
            }
        }
    }

    @Test
    void fourToolsAndStreamStayScopedInBothOrdersAndSkipOldCacheRows() throws Exception {
        for (AbstractBusinessTool tool : List.of(new ReportFinanceTool(), new FinanceStatsTool(),
                new ReportPaymentStatusTool(), new PaymentStatusTool())) {
            ReflectionTestUtils.setField(tool, "objectMapper", mapper);
            ReflectionTestUtils.setField(tool, "reportService", reports);
            AIIntentConfig intent = AIIntentConfig.builder().intentCode(tool.getToolName().toUpperCase(Locale.ROOT))
                    .intentName(tool.getToolName()).intentCategory("REPORT").toolName(tool.getToolName()).build();
            String session = UUID.randomUUID().toString();
            IntentExecuteResponse positive = ask(tool, intent, session, finance);
            assertBalances(financeData(positive), true);
            seedOldCache(session, tool.getToolName(), finance);
            IntentExecuteResponse denied = ask(tool, intent, session, priceHidden);
            assertBalances(financeData(denied), false);
            assertThat(denied.getFormattedText()).isEqualTo(DENIED);
            assertThat(denied.getMessage()).isEqualTo(DENIED);
            setFinanceLevel("-");
            assertBalances(financeData(ask(tool, intent, session, finance)), false);
            setFinanceLevel("rw");
            assertBalances(financeData(ask(tool, intent, session, finance)), true);
            if (tool instanceof ReportFinanceTool) {
                assertBalances(financeData(stream(tool, intent, session, finance)), true);
                IntentExecuteResponse streamed = stream(tool, intent, session, priceHidden);
                assertBalances(financeData(streamed), false);
                assertThat(streamed.getFormattedText()).isEqualTo(DENIED);
            }
        }
    }

    @Test
    void aScopedLedgerUsesTheSameOwnersOnTheRequestAndSseThreads() throws Exception {
        jdbc.update("INSERT INTO factory_role_data_scopes VALUES (?, 'finance_manager', 'SELF')", FACTORY);
        jdbc.update("UPDATE ar_ap_transactions SET operated_by=? WHERE factory_id=?", finance.id(), FACTORY);
        addLedger(FACTORY, "other-owner", "CUSTOMER", "AR_INVOICE", "1777.99");
        jdbc.update("UPDATE ar_ap_transactions SET operated_by=? WHERE id='other-owner'", priceHidden.id());
        assertBalances(getData(finance, "reports/finance"), true);
        assertThat(getData(finance, "finance/overview").path("totalReceivable").decimalValue()).isEqualByComparingTo("12302.11");
        var tool = new ReportFinanceTool();
        ReflectionTestUtils.setField(tool, "objectMapper", mapper);
        ReflectionTestUtils.setField(tool, "reportService", reports);
        var intent = AIIntentConfig.builder().intentCode("REPORT_FINANCE").intentName("Report")
                .intentCategory("REPORT").toolName(tool.getToolName()).build();
        assertBalances(financeData(stream(tool, intent, UUID.randomUUID().toString(), finance)), true);
        assertThat(getData(platform, "reports/finance").path("accountsReceivable").decimalValue())
                .isEqualByComparingTo("14080.10");
    }

    @Test
    void noticesUseTheBoundLanguage() throws Exception {
        for (var language : Map.of("zh-CN", DENIED,
                "en-US", "You do not have permission to view receivable, payable, or advance balances.",
                "it-IT", "Non hai il permesso di visualizzare gli importi di crediti, debiti o anticipi.").entrySet()) {
            try (var scope = RequestLocaleContext.bind(language.getKey())) {
                assertThat(getData(priceHidden, "reports/finance").path(ArApReportProjection.NOTICE).asText())
                        .isEqualTo(language.getValue());
            }
        }
    }

    private JsonNode getData(AuthenticatedActor actor, String path) throws Exception {
        return mapper.readTree(http.perform(get("/api/mobile/{factoryId}/" + path, FACTORY)
                        .requestAttr(AuthenticatedActor.REQUEST_ATTRIBUTE, actor).requestAttr("userId", actor.id()))
                .andExpect(status().isOk()).andReturn().getResponse().getContentAsString(StandardCharsets.UTF_8)).path("data");
    }

    private AuthenticatedActor user(String role) {
        User user = new User();
        user.setUsername(role);
        user.setPasswordHash("test-only");
        user.setFactoryId(FACTORY);
        user.setRoleCode(role);
        return new AuthenticatedActor(AuthenticatedActorType.FACTORY_USER, users.save(user).getId(), FACTORY, role);
    }

    private void setFinanceLevel(String level) {
        grants.setRoleModuleOverride(Map.of("finance_manager", Map.of("finance", level, "analytics", "r"),
                "viewer", Map.of("finance", "r", "analytics", "r", "sales", "r")));
        grants = configs.save(grants);
        permissions.invalidateCache();
    }

    private void addLedger(String factory, String counterparty, String type, String transaction, String amount) {
        var row = new ArApTransaction();
        row.setId(counterparty);
        row.setFactoryId(factory);
        row.setTransactionNumber(counterparty);
        row.setCounterpartyId(counterparty);
        row.setCounterpartyType(CounterpartyType.valueOf(type));
        row.setTransactionType(ArApTransactionType.valueOf(transaction));
        row.setAmount(new BigDecimal(amount));
        row.setBalanceAfter(BigDecimal.ZERO);
        row.setTransactionDate(TODAY);
        row.setApprovalStatus(ArApApprovalStatus.APPROVED);
        ledgerRows.saveAndFlush(row);
    }

    private IntentExecuteResponse ask(AbstractBusinessTool tool, AIIntentConfig intent, String session, AuthenticatedActor actor) {
        try (var scope = AuthenticatedActor.trustedAsyncScope(actor)) {
            IntentExecuteResponse answer = dispatch.executeWithTool(tool, FACTORY, intentRequest(intent, session),
                    intent, actor.id(), actor.role(), null);
            boolean masked = IntentTurnSharedSteps.applyCallerPriceView(advice, answer, actor.id());
            formatter.formatAndSet(answer, actor.id());
            IntentTurnSharedSteps.applyTextFallback(answer, null, FACTORY, masked);
            return answer;
        }
    }

    private IntentExecuteResponse stream(AbstractBusinessTool tool, AIIntentConfig intent, String session,
                                         AuthenticatedActor actor) throws Exception {
        AIIntentService recognition = mock(AIIntentService.class);
        when(recognition.getIntentByCode(FACTORY, intent.getIntentCode())).thenReturn(Optional.of(intent));
        when(recognition.getIntentByCode(intent.getIntentCode())).thenReturn(Optional.of(intent));
        when(recognition.hasPermission(intent.getIntentCode(), actor.role())).thenReturn(true);
        when(registry.getExecutor(tool.getToolName())).thenReturn(Optional.of(tool));
        var sse = new SseStreamingService(recognition, null, null, null, mapper, registry, dispatch,
                null, null, null);
        BusinessTypeGate typeGate = mock(BusinessTypeGate.class);
        when(typeGate.resolveDomain(FACTORY)).thenReturn("FACTORY");
        when(typeGate.check(FACTORY, intent)).thenReturn(Optional.empty());
        ReflectionTestUtils.setField(sse, "businessTypeGate", typeGate);
        ReflectionTestUtils.setField(sse, "priceView", advice);
        ReflectionTestUtils.setField(sse, "resultFormatterService", formatter);
        ReflectionTestUtils.setField(sse, "writeGuardService", new WriteGuardService());
        try {
            MockMvc streaming = standaloneSetup(new StreamEntry(sse))
                    .setMessageConverters(new MappingJackson2HttpMessageConverter(mapper)).build();
            var pending = streaming.perform(post("/stream").requestAttr(AuthenticatedActor.REQUEST_ATTRIBUTE, actor)
                            .contentType("application/json").content(mapper.writeValueAsString(intentRequest(intent, session))))
                    .andExpect(request().asyncStarted()).andReturn();
            pending.getAsyncResult(15000);
            String body = streaming.perform(asyncDispatch(pending)).andExpect(status().isOk())
                    .andReturn().getResponse().getContentAsString(StandardCharsets.UTF_8);
            assertThat(body).contains("event:complete");
            boolean result = false;
            for (String line : body.lines().toList()) {
                if (line.startsWith("event:")) result = line.equals("event:result");
                if (result && line.startsWith("data:")) {
                    return mapper.readValue(line.substring("data:".length()), IntentExecuteResponse.class);
                }
            }
            throw new AssertionError("No streamed result in " + body);
        } finally {
            sse.destroy();
        }
    }

    @RestController
    record StreamEntry(SseStreamingService service) {
        @PostMapping("/stream")
        SseEmitter stream(@RequestBody IntentExecuteRequest request, HttpServletRequest http) {
            AuthenticatedActor actor = AuthenticatedActor.current(http).orElseThrow();
            return service.executeStream(FACTORY, request, actor.id(), actor.role());
        }
    }

    private static IntentExecuteRequest intentRequest(AIIntentConfig intent, String session) {
        return IntentExecuteRequest.builder().intentCode(intent.getIntentCode()).userInput("查询")
                .context(Map.of("period", "week")).sessionId(session).build();
    }

    private void seedOldCache(String session, String tool, AuthenticatedActor actor) {
        String hash = jdbc.queryForObject("SELECT parameters_hash FROM tool_call_records WHERE session_id=? AND user_id=?",
                String.class, session, actor.id());
        String key = ToolCallCache.generateCacheKey(session, tool, hash);
        jdbc.update("""
                INSERT INTO tool_call_cache (cache_key, session_id, tool_name, parameters_hash,
                  cached_result, original_call_id, expires_at, hit_count)
                VALUES (?, ?, ?, ?, ?::jsonb, 1, ?, 0)
                ON CONFLICT (cache_key) DO UPDATE SET cached_result=EXCLUDED.cached_result, expires_at=EXCLUDED.expires_at
                """, key, session, tool, hash,
                "{\"success\":true,\"message\":\"stale amount 12302.11\",\"data\":{\"data\":{\"accountsReceivable\":12302.11}}}",
                LocalDateTime.now().plusMinutes(5));
        assertThat(cacheRows.findValidCache(key, LocalDateTime.now())).isPresent();
    }

    private JsonNode financeData(IntentExecuteResponse response) {
        assertThat(response.getStatus()).as("tool status: %s", response.getMessage()).isIn("SUCCESS", "COMPLETED");
        JsonNode data = mapper.valueToTree(response.getResultData());
        return data.has("financeData") ? data.path("financeData") : data.path("data");
    }

    private static void assertBalances(JsonNode report, boolean visible) {
        assertThat(report.isObject()).isTrue();
        if (visible) {
            AMOUNTS.forEach((key, amount) ->
                    assertThat(report.path(key).isNumber()).as(key).isTrue());
            AMOUNTS.forEach((key, amount) ->
                    assertThat(report.path(key).decimalValue()).as(key).isEqualByComparingTo(amount));
            assertThat(report.has(ArApReportProjection.NOTICE)).isFalse();
        } else {
            AMOUNTS.keySet().forEach(key -> assertThat(report.has(key)).as(key).isFalse());
            assertThat(report.path(ArApReportProjection.NOTICE).asText()).isEqualTo(DENIED);
        }
    }

    private static String workbookText(byte[] bytes) throws Exception {
        var file = Files.createTempFile("arap-report-", ".xlsx");
        try {
            Files.write(file, bytes);
            var text = new StringBuilder();
            var cells = new DataFormatter(Locale.ROOT);
            try (var workbook = WorkbookFactory.create(file.toFile(), null, true)) {
                for (var row : workbook.getSheetAt(0)) {
                    for (var cell : row) {
                        text.append(cells.formatCellValue(cell)).append('\n');
                    }
                }
            }
            assertThat(text).isNotEmpty();
            return text.toString();
        } finally {
            Files.delete(file);
        }
    }
}
