package com.cretas.aims.service.execution;

import com.cretas.aims.ai.dto.ToolCall;
import com.cretas.aims.ai.tool.AbstractBusinessTool;
import com.cretas.aims.ai.tool.TimeRangeFilter;
import com.cretas.aims.ai.tool.impl.workdesk.BalanceSheetQueryTool;
import com.cretas.aims.ai.tool.impl.workdesk.CashflowStatementQueryTool;
import com.cretas.aims.ai.tool.impl.workdesk.IncomeStatementQueryTool;
import com.cretas.aims.dto.ai.IntentExecuteResponse;
import com.cretas.aims.dto.finance.report.BalanceSheetDTO;
import com.cretas.aims.dto.finance.report.CashFlowDTO;
import com.cretas.aims.dto.finance.report.IncomeStatementDTO;
import com.cretas.aims.entity.User;
import com.cretas.aims.entity.config.AIIntentConfig;
import com.cretas.aims.entity.config.FactoryModuleConfig;
import com.cretas.aims.repository.UserRepository;
import com.cretas.aims.repository.config.FactoryModuleConfigRepository;
import com.cretas.aims.security.AuthenticatedActor;
import com.cretas.aims.security.AuthenticatedActorType;
import com.cretas.aims.security.BusinessRowScope;
import com.cretas.aims.security.PriceFieldResponseAdvice;
import com.cretas.aims.security.PriceSensitiveContext;
import com.cretas.aims.service.finance.BalanceSheetService;
import com.cretas.aims.service.finance.CashFlowService;
import com.cretas.aims.service.finance.IncomeStatementService;
import com.cretas.aims.service.finance.VoucherReportScopeTestSupport;
import com.cretas.aims.service.finance.VoucherReportScope;
import com.cretas.aims.service.impl.PermissionServiceImpl;
import com.cretas.aims.service.impl.ResultFormatterServiceImpl;
import com.cretas.aims.testutil.PermissionRepositoryFixtures;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.EnumSource;
import org.junit.jupiter.params.provider.NullAndEmptySource;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.test.util.ReflectionTestUtils;

import java.math.BigDecimal;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.CALLS_REAL_METHODS;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

class FinanceStatementReplyContractTest {
    private static final String FACTORY = "F006";
    private static final long FINANCE = 11L;
    private static final BigDecimal ASSETS = new BigDecimal("123456.78");

    // Pinned by executing mainVisibilityBaseline on main source before validating formatAndSet.
    private enum Caller {
        OWNER(10L, "factory_super_admin", true, true),
        FINANCE_MANAGER(FINANCE, "finance_manager", true, true),
        CASHIER(12L, "cashier", false, false),
        PROCUREMENT(13L, "procurement_manager", true, true),
        TYPED_PLATFORM(14L, "super_admin", false, false),
        FACTORY_PLATFORM_ROLE(15L, "platform_admin", true, true),
        ROW_SCOPED(16L, "finance_manager", true, true),
        NULL_VIEWER(FINANCE, "finance_manager", true, false);

        final long userId;
        final String role;
        final boolean incomeToolAmount;
        final boolean incomeViewerAmount;

        Caller(long userId, String role, boolean incomeToolAmount, boolean incomeViewerAmount) {
            this.userId = userId;
            this.role = role;
            this.incomeToolAmount = incomeToolAmount;
            this.incomeViewerAmount = incomeViewerAmount;
        }

        Long viewer() {
            return this == NULL_VIEWER ? null : userId;
        }

        AuthenticatedActor platformActor() {
            return this == TYPED_PLATFORM
                    ? new AuthenticatedActor(AuthenticatedActorType.PLATFORM_ADMIN, userId, null, role) : null;
        }
    }

    private final ObjectMapper mapper = new ObjectMapper();
    private final ResultFormatterServiceImpl formatter = new ResultFormatterServiceImpl();
    private final ToolDispatchService dispatcher = mock(ToolDispatchService.class, CALLS_REAL_METHODS);
    private final PriceFieldResponseAdvice priceView = new PriceFieldResponseAdvice();

    @BeforeEach
    void setUp() {
        PermissionServiceImpl permissions = new PermissionServiceImpl();
        PermissionRepositoryFixtures.installSuccessfulEmpty(permissions);
        UserRepository users = mock(UserRepository.class);
        for (Caller caller : Caller.values()) {
            if (caller != Caller.TYPED_PLATFORM) {
                when(users.findById(caller.userId)).thenReturn(Optional.of(user(caller.userId, caller.role)));
            }
        }
        FactoryModuleConfig config = new FactoryModuleConfig();
        config.setFactoryId(FACTORY);
        config.setRoleModuleOverride(Map.of("cashier", Map.of("finance", "rw")));
        FactoryModuleConfigRepository factoryConfig =
                (FactoryModuleConfigRepository) ReflectionTestUtils.getField(permissions, "factoryConfigRepo");
        when(factoryConfig.findByFactoryIdAndConfigVersion(FACTORY, 1)).thenReturn(List.of(config));
        ReflectionTestUtils.setField(priceView, "permissionService", permissions);
        ReflectionTestUtils.setField(priceView, "userRepository", users);
        ReflectionTestUtils.setField(priceView, "objectMapper", mapper);
        ReflectionTestUtils.setField(formatter, "priceView", priceView);
        ReflectionTestUtils.setField(dispatcher, "objectMapper", mapper);
    }

    @AfterEach
    void clearPriceScope() {
        PriceSensitiveContext.clear();
    }

    @Test
    void balanceSheetUsesTheAmountInTheToolEnvelope() throws Exception {
        IntentExecuteResponse response = balanceSheet(ASSETS, true, FINANCE);

        assertThat(mapper.valueToTree(response.getResultData()).at("/data/totalAssets").decimalValue())
                .isEqualByComparingTo(ASSETS);
        assertSameReply(response, "2026-05", "总资产 ¥123456.78");
    }

    @Test
    void noBalanceRowsExplainsWhatWasActuallyMissing() throws Exception {
        IntentExecuteResponse response = balanceSheet(BigDecimal.ZERO, false, FINANCE);

        assertSameReply(response, "2026-05", "暂无资产负债表数据", "已过账凭证未生成");
        assertThat(response.getMessage()).doesNotContain("期初", "¥");
        assertThat(mapper.valueToTree(response.getResultData()).at("/data/noPostedData").asBoolean()).isTrue();
    }

    @Test
    void zeroBalanceOnAnExistingRowIsNotMissing() throws Exception {
        IntentExecuteResponse response = balanceSheet(new BigDecimal("0.00"), true, FINANCE);

        assertSameReply(response, "总资产 ¥0.00");
        assertThat(response.getMessage()).doesNotContain("暂无资产负债表数据");
    }

    @Test
    void nullBalanceOnAnExistingRowIsNotZero() throws Exception {
        IntentExecuteResponse response = balanceSheet(null, true, FINANCE);

        assertSameReply(response, "总资产无金额");
        assertThat(response.getMessage()).doesNotContain("总资产 ¥", "¥null", "暂无资产负债表数据");
    }

    @ParameterizedTest
    @EnumSource(Caller.class)
    void mainVisibilityBaseline(Caller caller) throws Exception {
        verifyVisibility(caller, false);
    }

    @ParameterizedTest
    @EnumSource(Caller.class)
    void formatterPreservesMainVisibility(Caller caller) throws Exception {
        verifyVisibility(caller, true);
    }

    private void verifyVisibility(Caller caller, boolean format) throws Exception {
        BalanceSheetQueryTool balance = balanceTool(ASSETS, true);
        verifyAmount(caller, format, balance, "{\"year\":2026,\"month\":5}", "totalAssets", true, true);
        IncomeStatementQueryTool income = incomeTool(IncomeStatementDTO.builder()
                .totalRevenue(ASSETS).totalCost(BigDecimal.ONE).totalExpense(BigDecimal.ZERO)
                .grossMarginStatus(IncomeStatementDTO.GrossMarginStatus.CALCULABLE).build());
        verifyAmount(caller, format, income, "{\"startYear\":2026,\"startMonth\":5}", "totalRevenue",
                caller.incomeToolAmount, caller.incomeViewerAmount);
        CashflowStatementQueryTool cash = cashTool(ASSETS);
        verifyAmount(caller, format, cash, "{\"startYear\":2026,\"startMonth\":5}",
                "operatingNetCashFlow", true, true);
    }

    private void verifyAmount(Caller caller, boolean format, AbstractBusinessTool tool, String arguments,
                              String amountKey, boolean toolAmount, boolean viewerAmount) throws Exception {
        PriceSensitiveContext.clear();
        IntentExecuteResponse response = execute(tool, arguments, caller);
        if (caller == Caller.NULL_VIEWER) {
            // A separate viewer has no preceding tool call's approved DTO keys.
            PriceSensitiveContext.clear();
        }
        String message = response.getMessage();
        Object data = response.getResultData();
        String amountPath = "/data/" + amountKey;
        assertThat(message.contains(ASSETS.toPlainString())).as("tool message %s", amountKey).isEqualTo(toolAmount);
        assertThat(mapper.valueToTree(data).at(amountPath).isNumber()).as("tool data %s", amountKey).isEqualTo(toolAmount);
        assertThat(mapper.valueToTree(priceView.maskedViewFor(data, caller.viewer())).at(amountPath).isNumber())
                .as("existing viewer mask %s", amountKey).isEqualTo(viewerAmount);
        assertThat(mapper.valueToTree(data).at("/data/scopeApplied").asBoolean())
                .isEqualTo(caller == Caller.ROW_SCOPED);
        if (format) {
            try (var ignored = AuthenticatedActor.trustedAsyncScope(caller.platformActor())) {
                formatter.formatAndSet(response, caller.viewer());
            }
            assertThat(response.getFormattedText()).isNotBlank();
            assertThat(response.getFormattedText().contains(ASSETS.toPlainString()))
                    .as("%s formatted %s", caller, amountKey).isEqualTo(viewerAmount);
            assertThat(response.getMessage()).isEqualTo(message);
            assertThat(response.getResultData()).isSameAs(data);
        }
    }

    @Test
    void maskedIncomeKeepsTimeNoticeAndOriginalResponse() {
        IntentExecuteResponse response = IntentExecuteResponse.builder()
                .intentCode("INCOME_STATEMENT_QUERY").intentCategory("ANALYSIS")
                .message("2026-05 利润表: 营业收入 ¥123456.78")
                .resultData(Map.of("data", Map.of("totalRevenue", ASSETS),
                        TimeRangeFilter.NOT_APPLIED, Map.of("from", "2026-05-01", "to", "2026-05-20")))
                .build();

        formatter.formatAndSet(response, null);

        assertThat(response.getFormattedText()).contains("不能按时间筛选", "2026-05-01", "利润表（金额按权限不显示）")
                .doesNotContain("123456.78");
        assertThat(response.getMessage()).contains("123456.78");
        assertThat(mapper.valueToTree(response.getResultData()).at("/data/totalRevenue").isNumber()).isTrue();
    }

    @ParameterizedTest
    @NullAndEmptySource
    @ValueSource(strings = {" \t "})
    void absentStatementBodyUsesItsPeriod(String message) {
        IntentExecuteResponse response = IntentExecuteResponse.builder()
                .intentCode("CASHFLOW_STATEMENT_QUERY").intentCategory("ANALYSIS").message(message)
                .resultData(Map.of("data", Map.of("startYear", 2026, "startMonth", 4, "endYear", 2026, "endMonth", 5)))
                .build();

        formatter.formatAndSet(response, null);

        assertThat(response.getFormattedText()).isEqualTo("2026-04 至 2026-05 现金流量表：未取得正文");
    }

    @Test
    void maskedDataDoesNotReplaceTheMissingBodyFallback() {
        IntentExecuteResponse response = IntentExecuteResponse.builder().intentCode("INCOME_STATEMENT_QUERY")
                .intentCategory("ANALYSIS").message(" ")
                .resultData(Map.of("data", Map.of("startYear", 2026, "startMonth", 5, "totalRevenue", ASSETS)))
                .build();
        formatter.formatAndSet(response, null);
        assertThat(response.getFormattedText()).isEqualTo("2026-05 利润表：未取得正文");
    }

    @Test
    void restrictedEmptyRowsKeepTheirSummaryFields() throws Exception {
        IntentExecuteResponse response = execute(balanceTool(ASSETS, false), "{\"year\":2026,\"month\":5}", Caller.ROW_SCOPED);
        formatter.formatAndSet(response, Caller.ROW_SCOPED.viewer());
        assertThat(mapper.valueToTree(response.getResultData()).at("/data/totalAssets").decimalValue())
                .isEqualByComparingTo(ASSETS);
        assertSameReply(response, "当前账号的数据范围内没有");
    }

    @Test
    void absentDataPreservesMainMessageVisibilityAndCanStillExplainMissingBody() {
        IntentExecuteResponse response = IntentExecuteResponse.builder().intentCode("BALANCE_SHEET_QUERY")
                .intentCategory("ANALYSIS").message("2026-05 资产负债表: 总资产 ¥123456.78").build();
        formatter.formatAndSet(response, null);
        assertThat(response.getFormattedText()).isEqualTo(response.getMessage());

        response.setMessage(" ");
        formatter.formatAndSet(response, null);
        assertThat(response.getFormattedText()).isEqualTo("本期 资产负债表：未取得正文");
    }

    @Test
    void incomeStatementPreservesItsPostedDataDecision() throws Exception {
        IncomeStatementQueryTool tool = incomeTool(IncomeStatementDTO.builder()
                .totalRevenue(BigDecimal.ZERO).totalCost(BigDecimal.ZERO).totalExpense(BigDecimal.ZERO).build());

        assertSameReply(run(tool, "{\"startYear\":2026,\"startMonth\":5}", FINANCE),
                "2026-05", "暂无已过账的利润表数据");
    }

    @Test
    void cashFlowUsesTheToolsNetCashFields() throws Exception {
        assertSameReply(run(cashTool(new BigDecimal("17.20")), "{\"startYear\":2026,\"startMonth\":5}", FINANCE),
                "经营 ¥17.20", "净增加 ¥17.20");
    }

    private IncomeStatementQueryTool incomeTool(IncomeStatementDTO dto) {
        IncomeStatementQueryTool tool = new IncomeStatementQueryTool();
        IncomeStatementService service = mock(IncomeStatementService.class);
        when(service.generate(FACTORY, 2026, 5, 2026, 5)).thenReturn(dto);
        ReflectionTestUtils.setField(tool, "incomeStatementService", service);
        return tool;
    }

    private CashflowStatementQueryTool cashTool(BigDecimal amount) {
        CashflowStatementQueryTool tool = new CashflowStatementQueryTool();
        CashFlowService service = mock(CashFlowService.class);
        when(service.generate(FACTORY, 2026, 5, 2026, 5)).thenReturn(CashFlowDTO.builder()
                .operatingNetCashFlow(amount).investingNetCashFlow(BigDecimal.ZERO)
                .financingNetCashFlow(BigDecimal.ZERO).netIncreaseInCash(amount).endingCash(amount).build());
        ReflectionTestUtils.setField(tool, "cashFlowService", service);
        return tool;
    }

    private IntentExecuteResponse balanceSheet(BigDecimal assets, boolean hasRow, long viewer) throws Exception {
        return run(balanceTool(assets, hasRow), "{\"year\":2026,\"month\":5}", viewer);
    }

    private BalanceSheetQueryTool balanceTool(BigDecimal assets, boolean hasRow) {
        BalanceSheetQueryTool tool = new BalanceSheetQueryTool();
        BalanceSheetService service = mock(BalanceSheetService.class);
        List<BalanceSheetDTO.LineItem> rows = hasRow
                ? List.of(BalanceSheetDTO.LineItem.builder().accountCode("1001").amount(assets).build()) : List.of();
        when(service.generate(FACTORY, 2026, 5)).thenReturn(BalanceSheetDTO.builder()
                .factoryId(FACTORY).year(2026).month(5).assets(rows).liabilities(List.of()).equity(List.of())
                .totalAssets(assets).totalLiabilities(BigDecimal.ZERO).totalEquity(BigDecimal.ZERO).build());
        ReflectionTestUtils.setField(tool, "balanceSheetService", service);
        return tool;
    }

    private IntentExecuteResponse run(AbstractBusinessTool tool, String arguments, long viewer) throws Exception {
        return formatter.formatAndSet(execute(tool, arguments, Caller.FINANCE_MANAGER), viewer);
    }

    private IntentExecuteResponse execute(AbstractBusinessTool tool, String arguments, Caller caller) throws Exception {
        if (caller == Caller.ROW_SCOPED) {
            BusinessRowScope scope = mock(BusinessRowScope.class);
            when(scope.creatorIdsForExecution(FACTORY, caller.userId, caller.role)).thenReturn(List.of(caller.userId));
            ReflectionTestUtils.setField(tool, "voucherReportScope", new VoucherReportScope(scope));
        } else if (caller == Caller.TYPED_PLATFORM) {
            ReflectionTestUtils.setField(tool, "voucherReportScope", new VoucherReportScope(new BusinessRowScope(null, null)));
        } else {
            VoucherReportScopeTestSupport.callerSeesWholeFactory(tool);
        }
        ReflectionTestUtils.setField(tool, "objectMapper", mapper);
        ReflectionTestUtils.setField(tool, "priceView", priceView);
        String toolName = tool.getToolName();
        ToolCall call = ToolCall.of("statement", toolName, arguments);
        String json;
        Set<String> visibleKeys;
        try (var ignored = AuthenticatedActor.trustedAsyncScope(caller.platformActor())) {
            // Keep the same approved-key binding as ToolDispatchService.executeWithTool.
            PriceSensitiveContext.startRecordingVisible();
            try {
                json = tool.execute(call, Map.of("factoryId", FACTORY, "userId", caller.userId, "userRole", caller.role));
            } finally {
                visibleKeys = PriceSensitiveContext.stopRecordingVisible();
            }
        }
        AIIntentConfig intent = AIIntentConfig.builder().intentCode(toolName.toUpperCase(java.util.Locale.ROOT))
                .intentCategory("ANALYSIS").toolName(toolName).build();
        IntentExecuteResponse response = dispatcher.parseToolResultToResponse(json, intent);
        PriceSensitiveContext.approveKeys(response.getResultData(), visibleKeys);
        assertThat(response.getStatus()).as("tool execution: %s", response.getMessage()).isEqualTo("SUCCESS");
        return response;
    }

    private static void assertSameReply(IntentExecuteResponse response, String... expected) {
        assertThat(response.getMessage()).contains(expected);
        assertThat(response.getFormattedText()).isEqualTo(response.getMessage());
    }

    private static User user(long id, String role) {
        User user = new User();
        user.setId(id);
        user.setFactoryId(FACTORY);
        user.setRoleCode(role);
        user.setIsActive(true);
        return user;
    }
}
