package com.cretas.aims.service.execution;

import com.cretas.aims.ai.dto.ToolCall;
import com.cretas.aims.ai.tool.AbstractBusinessTool;
import com.cretas.aims.ai.tool.impl.workdesk.BalanceSheetQueryTool;
import com.cretas.aims.ai.tool.impl.workdesk.CashflowStatementQueryTool;
import com.cretas.aims.ai.tool.impl.workdesk.IncomeStatementQueryTool;
import com.cretas.aims.dto.ai.IntentExecuteResponse;
import com.cretas.aims.dto.finance.report.BalanceSheetDTO;
import com.cretas.aims.dto.finance.report.CashFlowDTO;
import com.cretas.aims.dto.finance.report.IncomeStatementDTO;
import com.cretas.aims.entity.User;
import com.cretas.aims.entity.config.AIIntentConfig;
import com.cretas.aims.repository.UserRepository;
import com.cretas.aims.security.PriceFieldResponseAdvice;
import com.cretas.aims.security.PriceSensitiveContext;
import com.cretas.aims.service.finance.BalanceSheetService;
import com.cretas.aims.service.finance.CashFlowService;
import com.cretas.aims.service.finance.IncomeStatementService;
import com.cretas.aims.service.finance.VoucherReportScopeTestSupport;
import com.cretas.aims.service.impl.PermissionServiceImpl;
import com.cretas.aims.service.impl.ResultFormatterServiceImpl;
import com.cretas.aims.testutil.PermissionRepositoryFixtures;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.test.util.ReflectionTestUtils;

import java.math.BigDecimal;
import java.util.List;
import java.util.Map;
import java.util.Optional;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.CALLS_REAL_METHODS;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

class FinanceStatementReplyContractTest {
    private static final String FACTORY = "F006";
    private static final long FINANCE = 11L;
    private static final long RESTRICTED = 12L;
    private static final BigDecimal ASSETS = new BigDecimal("123456.78");

    private final ObjectMapper mapper = new ObjectMapper();
    private final ResultFormatterServiceImpl formatter = new ResultFormatterServiceImpl();
    private final ToolDispatchService dispatcher = mock(ToolDispatchService.class, CALLS_REAL_METHODS);
    private final PriceFieldResponseAdvice priceView = new PriceFieldResponseAdvice();

    @BeforeEach
    void setUp() {
        PermissionServiceImpl permissions = new PermissionServiceImpl();
        PermissionRepositoryFixtures.installSuccessfulEmpty(permissions);
        UserRepository users = mock(UserRepository.class);
        when(users.findById(FINANCE)).thenReturn(Optional.of(user(FINANCE, "finance_manager")));
        when(users.findById(RESTRICTED)).thenReturn(Optional.of(user(RESTRICTED, "production_manager")));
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

    @Test
    void restrictedAccountHasNoAmountsInEitherReplyOrStructuredData() throws Exception {
        IntentExecuteResponse response = balanceSheet(ASSETS, true, RESTRICTED);

        assertSameReply(response, "金额按权限不显示");
        assertThat(response.getMessage()).doesNotContain("¥", ASSETS.toPlainString());
        assertThat(mapper.writeValueAsString(response.getResultData())).doesNotContain(ASSETS.toPlainString());
    }

    @Test
    void formatterChecksTheViewerEvenWhenTheOriginalToolMessageContainsAmounts() throws Exception {
        IntentExecuteResponse response = balanceSheet(ASSETS, true, FINANCE);
        assertThat(response.getMessage()).contains(ASSETS.toPlainString());

        formatter.formatAndSet(response, RESTRICTED);

        assertThat(response.getFormattedText()).contains("金额按权限不显示").doesNotContain("¥", ASSETS.toPlainString());
    }

    @Test
    void incomeStatementPreservesItsPostedDataDecision() throws Exception {
        IncomeStatementQueryTool tool = new IncomeStatementQueryTool();
        IncomeStatementService service = mock(IncomeStatementService.class);
        when(service.generate(FACTORY, 2026, 5, 2026, 5)).thenReturn(IncomeStatementDTO.builder()
                .totalRevenue(BigDecimal.ZERO).totalCost(BigDecimal.ZERO).totalExpense(BigDecimal.ZERO).build());
        ReflectionTestUtils.setField(tool, "incomeStatementService", service);

        assertSameReply(run(tool, "{\"startYear\":2026,\"startMonth\":5}", FINANCE),
                "2026-05", "暂无已过账的利润表数据");
    }

    @Test
    void cashFlowUsesTheToolsNetCashFields() throws Exception {
        CashflowStatementQueryTool tool = new CashflowStatementQueryTool();
        CashFlowService service = mock(CashFlowService.class);
        when(service.generate(FACTORY, 2026, 5, 2026, 5)).thenReturn(CashFlowDTO.builder()
                .operatingNetCashFlow(new BigDecimal("17.20")).investingNetCashFlow(BigDecimal.ZERO)
                .financingNetCashFlow(BigDecimal.ZERO).netIncreaseInCash(new BigDecimal("17.20")).build());
        ReflectionTestUtils.setField(tool, "cashFlowService", service);

        assertSameReply(run(tool, "{\"startYear\":2026,\"startMonth\":5}", FINANCE), "经营 ¥17.20", "净增加 ¥17.20");
    }

    private IntentExecuteResponse balanceSheet(BigDecimal assets, boolean hasRow, long viewer) throws Exception {
        BalanceSheetQueryTool tool = new BalanceSheetQueryTool();
        BalanceSheetService service = mock(BalanceSheetService.class);
        List<BalanceSheetDTO.LineItem> rows = hasRow
                ? List.of(BalanceSheetDTO.LineItem.builder().accountCode("1001").amount(assets).build()) : List.of();
        when(service.generate(FACTORY, 2026, 5)).thenReturn(BalanceSheetDTO.builder()
                .factoryId(FACTORY).year(2026).month(5).assets(rows).liabilities(List.of()).equity(List.of())
                .totalAssets(assets).totalLiabilities(BigDecimal.ZERO).totalEquity(BigDecimal.ZERO).build());
        ReflectionTestUtils.setField(tool, "balanceSheetService", service);
        return run(tool, "{\"year\":2026,\"month\":5}", viewer);
    }

    private IntentExecuteResponse run(AbstractBusinessTool tool, String arguments, long viewer) throws Exception {
        VoucherReportScopeTestSupport.callerSeesWholeFactory(tool);
        ReflectionTestUtils.setField(tool, "objectMapper", mapper);
        ReflectionTestUtils.setField(tool, "priceView", priceView);
        String toolName = tool.getToolName();
        ToolCall call = ToolCall.builder().id("statement").type("function")
                .function(ToolCall.FunctionCall.builder().name(toolName).arguments(arguments).build()).build();
        String json = tool.execute(call, Map.of("factoryId", FACTORY, "userId", viewer,
                "userRole", viewer == FINANCE ? "finance_manager" : "production_manager"));
        AIIntentConfig intent = AIIntentConfig.builder().intentCode(toolName.toUpperCase(java.util.Locale.ROOT))
                .intentCategory("ANALYSIS").toolName(toolName).build();
        IntentExecuteResponse response = dispatcher.parseToolResultToResponse(json, intent);
        assertThat(response.getStatus()).as("tool execution: %s", response.getMessage()).isEqualTo("SUCCESS");
        return formatter.formatAndSet(response, viewer);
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
