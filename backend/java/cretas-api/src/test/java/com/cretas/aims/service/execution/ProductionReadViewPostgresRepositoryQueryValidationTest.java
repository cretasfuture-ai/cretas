package com.cretas.aims.service.execution;

import com.cretas.aims.ai.tool.ToolExecutor;
import com.cretas.aims.ai.tool.ToolRbacEnforcer;
import com.cretas.aims.ai.tool.impl.report.ReportProductionTool;
import com.cretas.aims.ai.tool.impl.production.ProductionLineOutputRankTool;
import com.cretas.aims.ai.tool.impl.production.ProductionPlanOpenListTool;
import com.cretas.aims.config.IntentKnowledgeBase.QuestionType;
import com.cretas.aims.config.TimeNormalizationRules.TimeRange;
import com.cretas.aims.controller.AIIntentConfigController;
import com.cretas.aims.dto.ai.PreprocessedQuery;
import com.cretas.aims.dto.intent.IntentMatchResult;
import com.cretas.aims.entity.User;
import com.cretas.aims.entity.enums.DataScope;
import com.cretas.aims.entity.enums.ProductionPlanStatus;
import com.cretas.aims.exception.BusinessException;
import com.cretas.aims.integration.DisposablePostgresTargetGuard;
import com.cretas.aims.repository.ProductionBatchRepository;
import com.cretas.aims.repository.ProductionPlanRepository;
import com.cretas.aims.repository.UserRepository;
import com.cretas.aims.security.AuthenticatedActor;
import com.cretas.aims.security.BusinessRowScope;
import com.cretas.aims.security.DataScopeContext;
import com.cretas.aims.security.DataScopeResolver;
import com.cretas.aims.service.UserModuleAccessService;
import com.cretas.aims.service.config.FactoryConfigService;
import com.cretas.aims.service.impl.ProductionPlanServiceImpl;
import com.cretas.aims.service.impl.ResultFormatterServiceImpl;
import com.cretas.aims.service.processsecret.ProcessSecretAggregateExclusions;
import com.cretas.aims.service.production.ProductionLineOutputReadService;
import com.cretas.aims.utils.JwtUtil;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.persistence.EntityManager;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.jdbc.AutoConfigureTestDatabase;
import org.springframework.boot.test.autoconfigure.orm.jpa.DataJpaTest;
import org.springframework.boot.autoconfigure.domain.EntityScan;
import org.springframework.context.annotation.ComponentScan.Filter;
import org.springframework.context.annotation.Configuration;
import org.springframework.context.annotation.FilterType;
import org.springframework.data.jpa.repository.config.EnableJpaRepositories;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.core.io.ClassPathResource;
import org.springframework.jdbc.datasource.init.ScriptUtils;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.ContextConfiguration;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.nio.charset.StandardCharsets;
import java.sql.DriverManager;
import java.time.LocalDate;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.Mockito.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

@DataJpaTest(showSql = false, properties = {"spring.jpa.hibernate.ddl-auto=none", "spring.flyway.enabled=false"})
@ActiveProfiles("test")
@AutoConfigureTestDatabase(replace = AutoConfigureTestDatabase.Replace.NONE)
@EnabledIfEnvironmentVariable(named = "CRETAS_WORKFLOW_PG_VERIFY", matches = "true")
@ContextConfiguration(classes = ProductionReadViewPostgresRepositoryQueryValidationTest.JpaConfig.class)
class ProductionReadViewPostgresRepositoryQueryValidationTest {
    private static final String FACTORY = "F006";
    private static final String SCHEMA = "b414_" + UUID.randomUUID().toString().replace("-", "");
    private static final ObjectMapper MAPPER = new ObjectMapper().findAndRegisterModules();

    @Autowired JdbcTemplate jdbc;
    @Autowired ProductionBatchRepository batches;
    @Autowired ProductionPlanRepository plans;
    @Autowired EntityManager entityManager;

    @Configuration(proxyBeanMethods = false)
    @EntityScan("com.cretas.aims.entity")
    @EnableJpaRepositories(basePackageClasses = ProductionBatchRepository.class,
            includeFilters = @Filter(type = FilterType.ASSIGNABLE_TYPE,
                    classes = {ProductionBatchRepository.class, ProductionPlanRepository.class}))
    static class JpaConfig {}

    @BeforeAll
    static void createSchema() throws Exception {
        schemaSql("CREATE SCHEMA " + SCHEMA + "; SET search_path TO " + SCHEMA + "; " + """
                CREATE TABLE production_batches (
                    id bigint PRIMARY KEY, factory_id varchar NOT NULL, batch_number varchar, product_type_id varchar,
                    production_plan_id varchar, status varchar NOT NULL, batch_type varchar NOT NULL,
                    created_at timestamp, updated_at timestamp, start_time timestamp, end_time timestamp,
                    unit varchar, good_quantity numeric, quantity numeric, cost_incomplete boolean, deleted_at timestamp);
                CREATE TABLE processing_stage_records (
                    id bigint PRIMARY KEY, factory_id varchar, production_batch_id bigint REFERENCES production_batches(id),
                    stage_type varchar, created_at timestamp, updated_at timestamp);
                CREATE TABLE production_lines (
                    id varchar PRIMARY KEY, factory_id varchar, name varchar, created_at timestamp,
                    updated_at timestamp, deleted_at timestamp);
                CREATE TABLE scheduling_plans (
                    id varchar PRIMARY KEY, factory_id varchar, plan_date date, status varchar, created_at timestamp,
                    updated_at timestamp, deleted_at timestamp);
                CREATE TABLE line_schedules (
                    id varchar PRIMARY KEY, plan_id varchar REFERENCES scheduling_plans(id), production_plan_id varchar,
                    production_line_id varchar REFERENCES production_lines(id), batch_id bigint REFERENCES production_batches(id),
                    status varchar, version bigint, actual_start_time timestamp, actual_end_time timestamp);
                CREATE TABLE production_plans (
                    id varchar PRIMARY KEY, plan_number varchar, factory_id varchar, status varchar, created_by bigint,
                    planned_date date, product_type_id varchar, planned_quantity numeric, planned_unit varchar, vflag varchar,
                    is_locked boolean, skip_process_reporting boolean, self_approved boolean, created_at timestamp,
                    updated_at timestamp, deleted_at timestamp);
                CREATE TABLE ai_intent_configs (
                    id varchar(36) PRIMARY KEY, intent_code varchar UNIQUE, intent_name varchar, intent_category varchar,
                    tool_name varchar, sensitivity_level varchar, keywords jsonb, description text, priority int,
                    is_active boolean, business_type varchar, created_at timestamp, updated_at timestamp);
                CREATE TABLE factory_role_data_scopes (factory_id varchar, role_code varchar);
                """);
    }

    @AfterAll
    static void dropSchema() throws Exception {
        schemaSql("DROP SCHEMA IF EXISTS " + SCHEMA + " CASCADE");
    }

    private static void schemaSql(String sql) throws Exception {
        try (var connection = DriverManager.getConnection(pgUrl(), System.getenv("CRETAS_WORKFLOW_PG_USER"),
                System.getenv().getOrDefault("CRETAS_WORKFLOW_PG_PASSWORD", ""));
             var statement = connection.createStatement()) {
            statement.execute(sql);
        }
    }

    private static String pgUrl() {
        return DisposablePostgresTargetGuard.requireSafeUrl(System.getenv("CRETAS_WORKFLOW_PG_URL"));
    }

    @DynamicPropertySource
    static void postgres(DynamicPropertyRegistry r) {
        r.add("spring.datasource.url", ProductionReadViewPostgresRepositoryQueryValidationTest::pgUrl);
        r.add("spring.datasource.username", () -> System.getenv("CRETAS_WORKFLOW_PG_USER"));
        r.add("spring.datasource.password", () -> System.getenv().getOrDefault("CRETAS_WORKFLOW_PG_PASSWORD", ""));
        r.add("spring.datasource.driver-class-name", () -> "org.postgresql.Driver");
        r.add("spring.datasource.hikari.connection-init-sql", () -> "SET search_path TO " + SCHEMA);
        r.add("spring.jpa.database-platform", () -> "org.hibernate.dialect.PostgreSQLDialect");
    }

    @Test
    void monthlyCountUsesCreatedTimestampAndCountsEachBatchOnce() throws Exception {
        batch(1, FACTORY, "COMPLETED", "REGULAR", "2026-11-01 00:00:00", "2026-12-02 12:00:00", "kg", 10, false, null);
        batch(2, FACTORY, "PLANNED", "REGULAR", "2026-11-30 23:59:59.999999", null, "kg", 0, false, null);
        batch(3, FACTORY, "COMPLETED", "REGULAR", "2026-12-01 00:00:00", "2026-11-30 10:00:00", "kg", 10, false, null);
        batch(4, FACTORY, "COMPLETED", "REGULAR", "2026-10-31 23:59:59.999999", "2026-11-10 10:00:00", "kg", 8, false, null);
        batch(5, FACTORY, "COMPLETED", "REGULAR", "2026-11-02 10:00:00", "2026-11-05 10:00:00", "kg", 90, true, null);
        batch(6, FACTORY, "CANCELLED", "REGULAR", "2026-11-02 10:00:00", "2026-11-05 10:00:00", "kg", 90, false, null);
        batch(7, "FOREIGN", "PLANNED", "REGULAR", "2026-11-29 10:00:00", null, "kg", 0, false, null);
        batch(8, FACTORY, "COMPLETED", "CLERK_WIP", "2026-11-02 10:00:00", "2026-11-05 10:00:00", "kg", 90, false, null);
        jdbc.update("""
                INSERT INTO processing_stage_records
                  (id, factory_id, production_batch_id, stage_type, created_at, updated_at)
                VALUES (101, ?, 1, 'SLICING', now(), now()), (102, ?, 1, 'PACKAGING', now(), now())
                """, FACTORY, FACTORY);

        var tool = new ReportProductionTool();
        ReflectionTestUtils.setField(tool, "batchRepository", batches);
        JsonNode result = execute(tool, "PRODUCTION_BATCH_COUNT_QUERY", "本月生产批次有几个",
                Map.of(), "2026-11-01", "2026-11-30");
        assertThat(result.findValue("batchCount").asLong()).isEqualTo(2);
        assertThat(result.findValue("dateAxis").asText()).isEqualTo("createdAt");
        assertThat(result.findValue("startDate").asText()).isEqualTo("2026-11-01");
        assertThat(result.findValue("endDate").asText()).isEqualTo("2026-11-30");
        assertThat(result.path("formattedText").asText())
                .contains("2026-11-01", "2026-11-30", "按批次创建时间", "2 个").doesNotContain("本周", "kg");
    }

    @Test
    void lineRankingUsesActualAttributionAndDoesNotCompareUnits() throws Exception {
        line("A", "一线");
        line("B", "二线");
        batch(11, FACTORY, "COMPLETED", "REGULAR", "2026-10-01 00:00:00", "2026-11-16 12:00:00", "kg", 12, false, null);
        batch(12, FACTORY, "COMPLETED", "REGULAR", "2026-11-16 00:00:00", "2026-11-22 23:59:59.999999", "kg", 8, false, null);
        batch(13, FACTORY, "COMPLETED", "REGULAR", "2026-11-19 00:00:00", "2026-11-22 12:00:00", "箱", 200, false, null);
        batch(14, FACTORY, "COMPLETED", "REGULAR", "2026-11-16 00:00:00", "2026-11-22 12:00:00", "kg", 600, false, null);
        batch(15, FACTORY, "COMPLETED", "REGULAR", "2026-11-16 00:00:00", "2026-11-23 00:00:00", "kg", 900, false, null);
        batch(16, FACTORY, "COMPLETED", "REGULAR", "2026-11-16 00:00:00", "2026-11-22 17:00:00", "kg", 1000, false, null);
        batch(17, FACTORY, "COMPLETED", "REGULAR", "2026-11-16 00:00:00", "2026-11-22 17:00:00", "kg", 1, false, "APS-17");
        schedule("S11", "A", 11, true);
        schedule("S11b", "A", 11, true);
        schedule("S12", "B", 12, true);
        schedule("S13", "B", 13, true);
        schedule("S14", "B", 14, false);
        schedule("S15", "B", 15, true);
        schedule("S16A", "A", 16, true);
        schedule("S16B", "B", 16, true);
        jdbc.update("""
                INSERT INTO line_schedules
                    (id, plan_id, production_plan_id, production_line_id, status, version, actual_start_time)
                VALUES ('APS-S17', 'SP', 'APS-17', 'A', 'completed', 0, '2026-11-16 08:00:00')
                """);

        var exclusions = mock(ProcessSecretAggregateExclusions.class);
        when(exclusions.forCurrentCaller(FACTORY, "production_line_output_rank"))
                .thenReturn(ProcessSecretAggregateExclusions.Scope.EMPTY);
        var tool = new ProductionLineOutputRankTool(new ProductionLineOutputReadService(batches, exclusions));
        JsonNode result = execute(tool, "PRODUCTION_LINE_OUTPUT_RANK", "上周哪条线出得最多",
                Map.of(), "2026-11-16", "2026-11-22");
        var ranks = result.findValue("rankingsByUnit");
        assertThat(ranks.path("kg").size()).isEqualTo(1);
        assertThat(ranks.path("kg").get(0).path("lineId").asText()).isEqualTo("A");
        assertThat(ranks.path("kg").get(0).path("quantity").decimalValue()).isEqualByComparingTo("13");
        assertThat(ranks.path("箱").get(0).path("lineId").asText()).isEqualTo("B");
        assertThat(result.findValue("topN").asInt()).isEqualTo(1);
        assertThat(result.path("formattedText").asText()).contains("无法确定跨单位的第一名");

        JsonNode full = execute(tool, "PRODUCTION_LINE_OUTPUT_RANK", "上周两条实际产线按合格产出排序",
                Map.of("topN", 2), "2026-11-16", "2026-11-22");
        assertThat(full.findValue("rankingsByUnit").path("kg").get(1).path("quantity").decimalValue())
                .isEqualByComparingTo("8");
        JsonNode empty = execute(tool, "PRODUCTION_LINE_OUTPUT_RANK", "上一周产线排行",
                Map.of(), "2026-11-09", "2026-11-15");
        assertThat(empty.findValue("rankingsByUnit").isEmpty()).isTrue();
        assertThat(empty.path("formattedText").asText()).contains("没有可排名的产出").doesNotContain("一线", "二线");
    }

    @Test
    void openPlansUseExistingFactoryAndCreatorScopeBeforeListingStatuses() throws Exception {
        plan("OPEN-PLANNED", FACTORY, "PLANNED", 11, false);
        plan("OPEN-PENDING", FACTORY, "PENDING", 11, false);
        plan("OPEN-WORK", FACTORY, "IN_PROGRESS", 11, false);
        plan("OPEN-PAUSED", FACTORY, "PAUSED", 11, false);
        plan("EXCLUDE-DRAFT", FACTORY, "PREPARED", 11, false);
        plan("EXCLUDE-COMPLETE", FACTORY, "COMPLETED", 11, false);
        plan("EXCLUDE-CANCELLED", FACTORY, "CANCELLED", 11, false);
        plan("EXCLUDE-REVERSAL", FACTORY, "PENDING_APPROVAL", 11, false);
        plan("EXCLUDE-DELETED", FACTORY, "PLANNED", 11, true);
        plan("EXCLUDE-OWNER", FACTORY, "PLANNED", 22, false);
        plan("EXCLUDE-FACTORY", "FOREIGN", "PLANNED", 11, false);
        var resolver = mock(DataScopeResolver.class);
        var scope = new BusinessRowScope(resolver, jdbc);
        var users = mock(UserRepository.class);
        var factoryConfig = mock(FactoryConfigService.class);
        var userModules = mock(UserModuleAccessService.class);
        var service = new ProductionPlanServiceImpl(plans, batches, null, null, null, null, null,
                null, null, null, users, null, null, null);
        ReflectionTestUtils.setField(service, "businessRowScope", scope);
        ReflectionTestUtils.setField(service, "entityManager", entityManager);
        ReflectionTestUtils.setField(service, "productionPlanFactoryConfig", factoryConfig);
        ReflectionTestUtils.setField(service, "userModuleAccessService", userModules);
        var actor = new StreamTurnCollectorEntryParityContractTest.Harness(
                StreamTurnCollectorEntryParityContractTest.Entry.EXECUTE).actor();
        var user = new User();
        user.setId(actor.id());
        user.setFactoryId(FACTORY);
        user.setIsActive(true);
        jdbc.update("INSERT INTO factory_role_data_scopes (factory_id, role_code) VALUES (?, ?)", FACTORY, actor.role());
        var actorScope = DataScopeContext.builder().factoryId(FACTORY).userId(actor.id()).roleCode(actor.role())
                .scope(DataScope.CUSTOM).build();
        when(resolver.resolve(actor.id())).thenReturn(actorScope);
        when(resolver.resolveCreatedByChain(actorScope)).thenReturn(List.of(11L));
        when(users.findByIdAndFactoryId(actor.id(), FACTORY)).thenReturn(Optional.of(user));
        when(factoryConfig.isModuleEnabled(FACTORY, "production_plan")).thenReturn(true);
        when(userModules.canAccessModule(user, "production_plan")).thenReturn(true);

        JsonNode result = execute(new ProductionPlanOpenListTool(service), "PRODUCTION_PLAN_OPEN_LIST",
                "哪些生产计划还没完成", Map.of());
        verify(resolver).resolveCreatedByChain(actorScope);
        verify(userModules).canAccessModule(user, "production_plan");
        assertThat(result.findValue("totalCount").asInt()).isEqualTo(4);
        assertThat(result.findValuesAsText("planNumber")).containsExactly(
                "OPEN-PAUSED", "OPEN-PENDING", "OPEN-PLANNED", "OPEN-WORK");
        assertThat(result.toString()).doesNotContain("EXCLUDE-", "actualMaterialCost", "unitCost");
        when(userModules.canAccessModule(user, "production_plan")).thenReturn(false);
        assertThatThrownBy(() -> service.getProductionPlansByStatusForExecution(
                FACTORY, List.of(ProductionPlanStatus.PLANNED), actor.id(), actor.role()))
                .isInstanceOf(BusinessException.class).hasMessageContaining("无权查看生产计划");
    }

    @Test
    void additiveRegistrationIsIdempotentAndDoesNotChangeExistingConfig() {
        var script = new ClassPathResource("db/flyway/V20261125_82__production_read_view_intents.sql");
        jdbc.execute((java.sql.Connection connection) -> {
            ScriptUtils.executeSqlScript(connection, script);
            return null;
        });
        jdbc.update("UPDATE ai_intent_configs SET is_active = false WHERE intent_code = 'PRODUCTION_PLAN_OPEN_LIST'");
        jdbc.execute((java.sql.Connection connection) -> {
            ScriptUtils.executeSqlScript(connection, script);
            return null;
        });
        assertThat(jdbc.queryForList("SELECT tool_name FROM ai_intent_configs ORDER BY tool_name", String.class))
                .containsExactly("production_line_output_rank", "production_plan_open_list", "report_production");
        assertThat(jdbc.queryForObject("SELECT is_active FROM ai_intent_configs WHERE intent_code = "
                + "'PRODUCTION_PLAN_OPEN_LIST'", Boolean.class)).isFalse();
    }

    private JsonNode execute(ToolExecutor tool, String code, String question, Map<String, Object> params,
                             String... dateRange) throws Exception {
        var h = new StreamTurnCollectorEntryParityContractTest.Harness(StreamTurnCollectorEntryParityContractTest.Entry.EXECUTE);
        try {
            h.useRealDispatch();
            var rbac = mock(ToolRbacEnforcer.class);
            when(rbac.check(any(), anyMap())).thenReturn(ToolRbacEnforcer.Decision.allow());
            ReflectionTestUtils.setField(h.toolDispatch, "toolRbacEnforcer", rbac);
            when(h.priceView.maskedViewFor(any(), any())).thenAnswer(invocation -> invocation.getArgument(0));
            var formatter = new ResultFormatterServiceImpl();
            ReflectionTestUtils.setField(formatter, "priceView", h.priceView);
            when(h.formatter.formatAndSet(any(), any())).thenAnswer(
                    invocation -> formatter.formatAndSet(invocation.getArgument(0), invocation.getArgument(1)));
            ReflectionTestUtils.setField(tool, "objectMapper", MAPPER);
            var config = h.intent(code, code, tool.getToolName(), ToolExecutor.AccessMode.READ);
            when(h.toolRegistry.getExecutor(tool.getToolName())).thenReturn(Optional.of(tool));
            var decision = IntentMatchResult.builder().userInput(question).bestMatch(config)
                    .matchMethod(IntentMatchResult.MatchMethod.LLM).confidence(0.99)
                    .questionType(QuestionType.OPERATIONAL_COMMAND);
            if (dateRange.length != 0) {
                decision.preprocessedQuery(PreprocessedQuery.builder().originalInput(question).finalQuery(question)
                        .primaryTimeRange(TimeRange.of(LocalDate.parse(dateRange[0]).atStartOfDay(),
                                LocalDate.parse(dateRange[1]).atTime(23, 59, 59))).build());
            }
            h.recognizerAnswers(decision.build());
            var actor = h.actor();
            var jwt = mock(JwtUtil.class);
            when(jwt.getUserIdFromToken("test-only")).thenReturn(actor.id());
            when(jwt.getRoleFromToken("test-only")).thenReturn(actor.role());
            var mvc = MockMvcBuilders.standaloneSetup(new AIIntentConfigController(
                    h.recognizer, h.facade(), null, null, null, jwt, h.configService)).build();
            var result = mvc.perform(post("/api/mobile/{factory}/ai-intents/execute", FACTORY)
                            .header("Authorization", "Bearer test-only").requestAttr(AuthenticatedActor.REQUEST_ATTRIBUTE, actor)
                            .contentType("application/json").content(MAPPER.writeValueAsBytes(
                                    Map.of("userInput", question, "mode", "READ", "context", params))))
                    .andExpect(status().isOk()).andReturn().getResponse().getContentAsString(StandardCharsets.UTF_8);
            var response = MAPPER.readTree(result).path("data");
            assertThat(h.recognitionCalls()).isEqualTo(1);
            assertThat(response.path("intentCode").asText()).as(result).isEqualTo(code);
            assertThat(response.path("status").asText()).as(result).isEqualTo("SUCCESS");
            if (dateRange.length != 0) {
                JsonNode read = response.path("metadata").path("readQuery");
                assertThat(read.path("toolName").asText()).isEqualTo(tool.getToolName());
                assertThat(read.path("params").path("startDate").asText()).isEqualTo(dateRange[0]);
                assertThat(read.path("params").path("endDate").asText()).isEqualTo(dateRange[1]);
            }
            return response;
        } finally {
            if (h.sse != null) h.sse.destroy();
        }
    }

    private void batch(long id, String factory, String status, String batchType, String created, String ended,
                       String unit, int good, boolean deleted, String plan) {
        jdbc.update("""
                INSERT INTO production_batches
                    (id, factory_id, batch_number, product_type_id, production_plan_id, status, batch_type,
                     created_at, updated_at, end_time, unit, good_quantity, quantity, cost_incomplete, deleted_at)
                VALUES (?, ?, ?, 'PT', ?, ?, ?, CAST(? AS timestamp), now(), CAST(? AS timestamp), ?, ?, 1, false,
                        CASE WHEN ? THEN now() END)
                """, id, factory, "B" + id, plan, status, batchType, created, ended, unit, good, deleted);
    }

    private void line(String id, String name) {
        jdbc.update("INSERT INTO production_lines (id, factory_id, name, created_at, updated_at) VALUES (?, ?, ?, now(), now())",
                id, FACTORY, name);
    }

    private void schedule(String id, String line, long batchId, boolean actual) {
        jdbc.update("""
                INSERT INTO scheduling_plans (id, factory_id, plan_date, status, created_at, updated_at)
                VALUES ('SP', ?, '2026-11-16', 'completed', now(), now()) ON CONFLICT (id) DO NOTHING
                """, FACTORY);
        jdbc.update("""
                INSERT INTO line_schedules (id, plan_id, production_line_id, batch_id, status, version, actual_start_time)
                VALUES (?, 'SP', ?, ?, ?, 0, CASE WHEN ? THEN TIMESTAMP '2026-11-15 12:00:00' END)
                """, id, line, batchId, actual ? "completed" : "pending", actual);
    }

    private void plan(String number, String factory, String status, long creator, boolean deleted) {
        jdbc.update("""
                INSERT INTO production_plans (id, plan_number, factory_id, status, created_by, planned_date,
                    product_type_id, planned_quantity, planned_unit, vflag, is_locked, skip_process_reporting,
                    self_approved, created_at, updated_at, deleted_at)
                VALUES (?, ?, ?, ?, ?, ?, 'PT', 1, 'kg', 'UNCREATED', false, false, false,
                        now(), now(), CASE WHEN ? THEN now() END)
                """, number, number, factory, status, creator, LocalDate.of(2026, 11, 18), deleted);
    }
}
