package com.cretas.aims.integration;

import com.cretas.aims.audit.PlatformDataAccessLogInterceptor;
import com.cretas.aims.client.AgentInsightsClient;
import com.cretas.aims.config.DemoReadOnlyInterceptor;
import com.cretas.aims.config.JwtAuthInterceptor;
import com.cretas.aims.config.ModuleEnabledInterceptor;
import com.cretas.aims.config.PermissionInterceptor;
import com.cretas.aims.config.RequireRoleInterceptor;
import com.cretas.aims.config.WebMvcConfig;
import com.cretas.aims.config.smartbi.PythonSmartBIConfig;
import com.cretas.aims.controller.FactorySettingsController;
import com.cretas.aims.controller.SmartBIDashboardController;
import com.cretas.aims.controller.UserController;
import com.cretas.aims.entity.Factory;
import com.cretas.aims.entity.FactorySettings;
import com.cretas.aims.entity.User;
import com.cretas.aims.entity.enums.FactoryType;
import com.cretas.aims.exception.GlobalExceptionHandler;
import com.cretas.aims.i18n.FactoryLocaleResolver;
import com.cretas.aims.i18n.RequestLocaleInterceptor;
import com.cretas.aims.mapper.UserMapper;
import com.cretas.aims.repository.FactoryRepository;
import com.cretas.aims.repository.FactorySettingsRepository;
import com.cretas.aims.repository.UserRepository;
import com.cretas.aims.security.DataScopeRouteInterceptor;
import com.cretas.aims.security.ProcessSecretGuardInterceptor;
import com.cretas.aims.service.FactoryAIService;
import com.cretas.aims.service.MobileService;
import com.cretas.aims.service.PermissionService;
import com.cretas.aims.service.impl.FactorySettingsServiceImpl;
import com.cretas.aims.service.impl.UserServiceImpl;
import com.cretas.aims.service.mobile.WebLoginSessionService;
import com.cretas.aims.service.processsecret.ProcessSecretAccessService;
import com.cretas.aims.repository.inventory.PurchaseOrderRepository;
import com.cretas.aims.utils.ExcelUtil;
import com.cretas.aims.utils.JwtUtil;
import com.cretas.aims.service.TokenBlacklistService;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpServer;
import org.flywaydb.core.Flyway;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.actuate.autoconfigure.security.servlet.ManagementWebSecurityAutoConfiguration;
import org.springframework.boot.autoconfigure.EnableAutoConfiguration;
import org.springframework.boot.autoconfigure.domain.EntityScan;
import org.springframework.boot.autoconfigure.security.servlet.SecurityAutoConfiguration;
import org.springframework.boot.autoconfigure.security.servlet.UserDetailsServiceAutoConfiguration;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.mock.mockito.MockBean;
import org.springframework.boot.test.web.server.LocalServerPort;
import org.springframework.context.annotation.Configuration;
import org.springframework.context.annotation.Import;
import org.springframework.data.jpa.repository.config.EnableJpaRepositories;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.util.ReflectionTestUtils;

import javax.sql.DataSource;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.sql.DriverManager;
import java.time.Duration;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.when;

/** Embedded Tomcat over TCP, production MVC/auth/settings/SSE wiring and isolated PostgreSQL. */
@SpringBootTest(classes = LocalePostgresRepositoryQueryValidationTest.Runtime.class,
        webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT, properties = {
        "spring.flyway.enabled=false",
        "spring.jpa.hibernate.ddl-auto=create-only",
        "spring.jpa.show-sql=false",
        "spring.jpa.database-platform=org.hibernate.dialect.PostgreSQLDialect",
        "spring.jpa.properties.hibernate.dialect=org.hibernate.dialect.PostgreSQLDialect",
        "spring.datasource.hikari.data-source-properties.stringtype=unspecified",
        "spring.sql.init.mode=never",
        "management.endpoint.health.validate-group-membership=false"
})
@EnabledIfEnvironmentVariable(named = "CRETAS_WORKFLOW_PG_VERIFY", matches = "true")
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@DirtiesContext(classMode = DirtiesContext.ClassMode.AFTER_CLASS)
class LocalePostgresRepositoryQueryValidationTest {
    private static final String WEIMEI = "FOOD_0000_001";
    private static final String OTHER = "QA-LOCALE-OTHER";
    private static final String SCHEMA = "locale_contract_" + UUID.randomUUID().toString().replace("-", "");
    private static HttpServer upstream;

    @Configuration(proxyBeanMethods = false)
    @EnableAutoConfiguration(exclude = {SecurityAutoConfiguration.class,
            UserDetailsServiceAutoConfiguration.class, ManagementWebSecurityAutoConfiguration.class})
    @EntityScan("com.cretas.aims.entity")
    @EnableJpaRepositories("com.cretas.aims.repository")
    @Import({WebMvcConfig.class, JwtAuthInterceptor.class, JwtUtil.class, PermissionInterceptor.class,
            DemoReadOnlyInterceptor.class, RequireRoleInterceptor.class, GlobalExceptionHandler.class,
            RequestLocaleInterceptor.class, FactoryLocaleResolver.class, UserMapper.class, UserServiceImpl.class,
            FactorySettingsServiceImpl.class, FactorySettingsController.class, UserController.class,
            SmartBIDashboardController.class, PythonSmartBIConfig.class, AgentInsightsClient.class})
    static class Runtime {
    }

    @MockBean TokenBlacklistService blacklist;
    @MockBean WebLoginSessionService loginSessions;
    @MockBean ModuleEnabledInterceptor modules;
    @MockBean DataScopeRouteInterceptor dataScope;
    @MockBean ProcessSecretGuardInterceptor processSecrets;
    @MockBean PlatformDataAccessLogInterceptor audit;
    @MockBean PermissionService permissionService;
    @MockBean FactoryAIService factoryAIService;
    @MockBean ProcessSecretAccessService processSecretAccessService;
    @MockBean MobileService mobileService;
    @MockBean ExcelUtil excelUtil;
    @MockBean PasswordEncoder encoder;
    @MockBean com.cretas.aims.service.smartbi.SalesAnalysisService salesAnalysis;
    @MockBean com.cretas.aims.service.smartbi.DepartmentAnalysisService departmentAnalysis;
    @MockBean com.cretas.aims.service.smartbi.RegionAnalysisService regionAnalysis;
    @MockBean com.cretas.aims.service.smartbi.FinanceAnalysisService financeAnalysis;
    @MockBean com.cretas.aims.service.smartbi.InventoryHealthAnalysisService inventoryAnalysis;
    @MockBean com.cretas.aims.service.smartbi.ProcurementAnalysisService procurementAnalysis;
    @MockBean com.cretas.aims.service.smartbi.RecommendationService recommendations;
    @MockBean com.cretas.aims.service.smartbi.SmartBIService smartBIService;
    @MockBean com.cretas.aims.service.smartbi.chart.AdaptiveChartGenerator chartGenerator;
    @MockBean com.cretas.aims.service.smartbi.DynamicAnalysisService dynamicAnalysis;

    @Autowired FactoryRepository factories;
    @Autowired FactorySettingsRepository settings;
    @Autowired UserRepository users;
    @Autowired JdbcTemplate jdbc;
    @Autowired DataSource dataSource;
    @Autowired ObjectMapper json;
    @Autowired JwtUtil jwt;
    @Autowired AgentInsightsClient insights;
    @LocalServerPort int port;

    private final HttpClient http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(10)).build();

    @DynamicPropertySource
    static void configure(DynamicPropertyRegistry registry) throws Exception {
        String url = DisposablePostgresTargetGuard.requireSafeUrl(System.getenv("CRETAS_WORKFLOW_PG_URL"));
        String user = System.getenv("CRETAS_WORKFLOW_PG_USER");
        String password = System.getenv().getOrDefault("CRETAS_WORKFLOW_PG_PASSWORD", "");
        try (var connection = DriverManager.getConnection(url, user, password);
             var statement = connection.createStatement()) {
            statement.execute("CREATE SCHEMA IF NOT EXISTS " + SCHEMA);
        }
        registry.add("spring.datasource.url", () -> url);
        registry.add("spring.datasource.username", () -> user);
        registry.add("spring.datasource.password", () -> password);
        registry.add("spring.datasource.driver-class-name", () -> "org.postgresql.Driver");
        registry.add("spring.datasource.hikari.connection-init-sql", () -> "SET search_path TO " + SCHEMA + ", public");
        registry.add("spring.jpa.properties.hibernate.default_schema", () -> SCHEMA);
        registry.add("cretas.jwt.secret", () -> UUID.randomUUID().toString());
        upstream = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        upstream.createContext("/", exchange -> {
            String observed = exchange.getRequestHeaders().getFirst("Accept-Language");
            byte[] sse = ("data: received=" + observed + "\n\n").getBytes(StandardCharsets.UTF_8);
            try (exchange) {
                exchange.getResponseHeaders().set("Content-Type", "text/event-stream");
                exchange.sendResponseHeaders(200, sse.length);
                exchange.getResponseBody().write(sse);
            }
        });
        upstream.start();
        registry.add("python-smartbi.url", () -> "http://127.0.0.1:" + upstream.getAddress().getPort());
    }

    @AfterAll
    static void stopUpstream() {
        if (upstream != null) upstream.stop(0);
    }

    @BeforeAll
    void applyMigrationToLegacyRows() {
        ReflectionTestUtils.setField(insights, "internalSecret", UUID.randomUUID().toString());
        factories.save(newFactory(WEIMEI));
        factories.save(newFactory(OTHER));
        settings.save(FactorySettings.builder().factoryId(WEIMEI).language("zh-CN").currency("EUR").build());
        settings.save(FactorySettings.builder().factoryId(OTHER).language("zh-CN").build());
        jdbc.execute("ALTER TABLE users DROP COLUMN preferred_language");
        var result = Flyway.configure().dataSource(dataSource).schemas(SCHEMA)
                .locations("classpath:db/flyway").baselineOnMigrate(true).baselineVersion("20261121.02")
                .target("20261122.01").load().migrate();
        assertThat(result.migrationsExecuted).isEqualTo(1);
        assertThat(settings.findByFactoryId(WEIMEI).orElseThrow().getVersion()).isEqualTo(1L);
    }

    @Test
    void supportedHeaderWinsByQualityAndIgnoresUnsupportedRanges() throws Exception {
        String actor = token(WEIMEI, "en-US", "factory_super_admin");
        assertLanguage(request("GET", display(WEIMEI), actor, "fr-FR, EN-US;q=0.4, ZH-cn;q=0.9", null), "zh-CN");
    }

    @Test
    void unsupportedWildcardBareAndZeroWeightFallThroughToPersonalPreference() throws Exception {
        String actor = token(WEIMEI, "en-US", "factory_super_admin");
        assertLanguage(request("GET", display(WEIMEI), actor, " fr-FR, *, en, it-IT;q=0, zh-CN;q=1.1 ", null), "en-US");
    }

    @Test
    void migrationSeedsWeimeiAndKeepsExistingCurrencyAndChineseDefault() throws Exception {
        var response = request("GET", display(WEIMEI), token(WEIMEI, null, "factory_super_admin"), null, null);
        assertLanguage(response, "it-IT");
        assertThat(data(response).path("language").asText()).isEqualTo("it-IT");
        assertThat(data(response).path("currency").asText()).isEqualTo("EUR");

        response = request("GET", display(OTHER), token(OTHER, null, "factory_super_admin"), null, null);
        assertLanguage(response, "zh-CN");
        assertThat(data(response).path("language").asText()).isEqualTo("zh-CN");
    }

    @Test
    void absentFactoryRowUsesChineseWithoutCreatingASettingInLocaleResolution() throws Exception {
        String unset = "QA-LOCALE-UNSET";
        factories.save(newFactory(unset));
        var response = request("PUT", profile(unset), token(unset, null, "warehouse_manager"), null, "{}");
        assertLanguage(response, "zh-CN");
        assertThat(settings.findByFactoryId(unset)).isEmpty();
    }

    @Test
    void profilePersistsCanonicalValueOmissionPreservesAndExplicitNullRestoresInheritance() throws Exception {
        String actor = token(WEIMEI, null, "warehouse_manager");
        var saved = request("PUT", profile(WEIMEI), actor, null,
                "{\"preferredLanguage\":\"EN-us\",\"factoryId\":\"QA-LOCALE-OTHER\",\"roleCode\":\"factory_super_admin\"}");
        assertThat(saved.statusCode()).isEqualTo(200);
        assertThat(data(saved).path("preferredLanguage").asText()).isEqualTo("en-US");
        assertThat(data(saved).path("factoryId").asText()).isEqualTo(WEIMEI);
        assertThat(data(saved).path("roleCode").asText()).isEqualToIgnoringCase("warehouse_manager");
        assertLanguage(request("GET", display(WEIMEI), actor, null, null), "en-US");

        assertThat(request("PUT", profile(WEIMEI), actor, null, "{\"fullName\":\"Locale User\"}").statusCode()).isEqualTo(200);
        assertThat(request("PUT", profile(WEIMEI), actor, null, "{\"preferredLanguage\":\"de-DE\"}").statusCode()).isEqualTo(400);
        assertLanguage(request("GET", display(WEIMEI), actor, null, null), "en-US");
        assertThat(request("PUT", profile(WEIMEI), actor, null, "{\"preferredLanguage\":null}").statusCode()).isEqualTo(200);
        assertLanguage(request("GET", display(WEIMEI), actor, null, null), "it-IT");
    }

    @Test
    void crossFactoryReadAndWriteDeniedAndSameFactorySettingsCanBeSaved() throws Exception {
        String actorA = token(WEIMEI, null, "factory_super_admin");
        String actorB = token(OTHER, null, "factory_super_admin");
        try {
            assertThat(request("PUT", display(OTHER) + "?language=en-US", actorB, null, null).statusCode()).isEqualTo(200);
            var denied = request("GET", display(OTHER), actorA, "it-IT", null);
            assertThat(denied.statusCode()).isEqualTo(403);
            assertThat(denied.headers().firstValue("Content-Language")).contains("zh-CN");
            assertThat(request("PUT", display(OTHER) + "?language=it-IT", actorA, null, null).statusCode()).isEqualTo(403);
            assertThat(request("PUT", profile(OTHER), actorA, null, "{\"preferredLanguage\":\"it-IT\"}").statusCode()).isEqualTo(403);
            assertThat(request("PUT", display(OTHER) + "?language=fr-FR", actorB, null, null).statusCode()).isEqualTo(400);
            var persisted = request("GET", display(OTHER), actorB, null, null);
            assertLanguage(persisted, "en-US");
            assertThat(data(persisted).path("language").asText()).isEqualTo("en-US");
        } finally {
            assertThat(request("PUT", display(OTHER) + "?language=zh-CN", actorB, null, null).statusCode()).isEqualTo(200);
        }
    }

    @Test
    void fullFactorySettingsPutAcceptsItalianAndKeepsTheCanonicalValue() throws Exception {
        String actor = token(OTHER, null, "factory_super_admin");
        String path = "/api/mobile/" + OTHER + "/settings";
        try {
            var updated = request("PUT", path, actor, null,
                    "{\"factoryId\":\"%s\",\"language\":\"IT-it\"}".formatted(OTHER));
            assertThat(updated.statusCode()).as(updated.body()).isEqualTo(200);
            assertThat(data(updated).path("language").asText()).isEqualTo("it-IT");
            assertLanguage(request("GET", display(OTHER), actor, null, null), "it-IT");
        } finally {
            assertThat(request("PUT", display(OTHER) + "?language=zh-CN", actor, null, null).statusCode()).isEqualTo(200);
        }
    }

    @Test
    void actualSmartBiSseWorkerForwardsCapturedLocaleToUpstream() throws Exception {
        String route = "/api/mobile/" + WEIMEI + "/smart-bi/dashboard/executive/insights/custom/stream"
                + "?startDate=2026-01-01&endDate=2026-01-02";
        String actor = token(WEIMEI, "en-US", "factory_super_admin");
        var overridden = request("GET", route, actor, "it-IT", null);
        assertLanguage(overridden, "it-IT");
        assertThat(overridden.body()).contains("received=it-IT");
        var personal = request("GET", route, actor, null, null);
        assertLanguage(personal, "en-US");
        assertThat(personal.body()).contains("received=en-US");
    }

    private static Factory newFactory(String id) {
        Factory factory = new Factory();
        factory.setId(id);
        factory.setName(id);
        factory.setType(FactoryType.FACTORY);
        factory.setIsActive(true);
        return factory;
    }

    private String token(String factoryId, String language, String role) throws Exception {
        when(modules.preHandle(any(), any(), any())).thenReturn(true);
        when(dataScope.preHandle(any(), any(), any())).thenReturn(true);
        when(processSecrets.preHandle(any(), any(), any())).thenReturn(true);
        when(audit.preHandle(any(), any(), any())).thenReturn(true);
        when(permissionService.hasAnyPermission(any(User.class), any(String[].class))).thenReturn(true);
        User user = new User();
        user.setUsername("locale-" + UUID.randomUUID());
        user.setPasswordHash("unused-test-fixture");
        user.setFactoryId(factoryId);
        user.setRoleCode(role);
        user.setIsActive(true);
        user.setPreferredLanguage(language);
        user = users.save(user);
        return jwt.generateToken(user.getId(), factoryId, user.getUsername(), role);
    }

    private static String display(String factory) {
        return "/api/mobile/" + factory + "/settings/display";
    }

    private static String profile(String factory) {
        return "/api/mobile/" + factory + "/users/me/profile";
    }

    private HttpResponse<String> request(String method, String path, String token, String language, String body)
            throws IOException, InterruptedException {
        var request = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + path))
                .timeout(Duration.ofSeconds(15)).header("Authorization", "Bearer " + token);
        if (language != null) request.header("Accept-Language", language);
        if (body != null) request.header("Content-Type", "application/json");
        return http.send(request.method(method, body == null ? HttpRequest.BodyPublishers.noBody()
                : HttpRequest.BodyPublishers.ofString(body)).build(), HttpResponse.BodyHandlers.ofString());
    }

    private JsonNode data(HttpResponse<String> response) throws IOException {
        return json.readTree(response.body()).path("data");
    }

    private static void assertLanguage(HttpResponse<String> response, String expected) {
        assertThat(response.statusCode()).as(response.body()).isEqualTo(200);
        assertThat(response.headers().firstValue("Content-Language")).contains(expected);
    }
}
