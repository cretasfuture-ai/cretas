package com.cretas.aims.service.execution;

import com.cretas.aims.ai.dto.ToolCall;
import com.cretas.aims.ai.tool.AbstractBusinessTool;
import com.cretas.aims.ai.tool.ToolExecutor;
import com.cretas.aims.ai.tool.impl.workdesk.BalanceSheetQueryTool;
import com.cretas.aims.ai.tool.impl.workdesk.CashflowStatementQueryTool;
import com.cretas.aims.ai.tool.impl.workdesk.IncomeStatementQueryTool;
import com.cretas.aims.dto.ai.IntentExecuteRequest;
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
import com.cretas.aims.service.execution.IntentTurnSharedStepsEntryParityContractTest.Entry;
import com.cretas.aims.service.execution.IntentTurnSharedStepsEntryParityContractTest.Harness;
import com.cretas.aims.service.finance.BalanceSheetService;
import com.cretas.aims.service.finance.CashFlowService;
import com.cretas.aims.service.finance.IncomeStatementService;
import com.cretas.aims.service.finance.VoucherReportScope;
import com.cretas.aims.service.finance.VoucherReportScopeTestSupport;
import com.cretas.aims.service.impl.PermissionServiceImpl;
import com.cretas.aims.service.impl.ResultFormatterServiceImpl;
import com.cretas.aims.testutil.PermissionRepositoryFixtures;
import com.cretas.aims.utils.SecurityUtils;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.Arguments;
import org.junit.jupiter.params.provider.EnumSource;
import org.junit.jupiter.params.provider.MethodSource;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.web.servlet.mvc.method.annotation.SseEmitter;

import java.math.BigDecimal;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.regex.Pattern;
import java.util.stream.Stream;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.CALLS_REAL_METHODS;
import static org.mockito.Mockito.doCallRealMethod;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

class FinanceStatementReplyContractTest {
    private static final String FACTORY = "F006";
    private static final long FINANCE = 11L;
    private static final BigDecimal ASSETS = new BigDecimal("123456.78");
    private static final Pattern CURRENCY = Pattern.compile("¥(-?[0-9][0-9,]*(?:\\.[0-9]+)?)");
    private static final Pattern PERCENT = Pattern.compile("(-?[0-9]+(?:\\.[0-9]+)?)%");
    private static final List<String> MONEY_KEYS = List.of("totalAssets", "totalLiabilities", "totalEquity",
            "currentAssets", "accountsPayable", "totalRevenue", "totalCost", "grossProfit", "operatingProfit",
            "netProfit", "totalExpense", "incomeTax", "operatingInflow", "operatingOutflow", "investingInflow",
            "financingInflow", "netCashFlow", "operatingNetCashFlow", "investingNetCashFlow",
            "financingNetCashFlow", "netIncreaseInCash", "beginningCash", "endingCash");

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

    private final ObjectMapper mapper = new ObjectMapper().findAndRegisterModules();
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

    static Stream<Arguments> exitsAndViewers() {
        return Stream.of(Entry.values()).flatMap(entry ->
                Stream.of(Caller.values()).map(caller -> Arguments.of(entry, caller)));
    }

    @ParameterizedTest
    @MethodSource("exitsAndViewers")
    void statementAmountsComeOnlyFromTheFinalVisibleData(Entry entry, Caller caller) throws Exception {
        checkStatement(entry, caller, balanceTool(ASSETS, true), "{\"year\":2026,\"month\":5}", "totalAssets", true);
        checkStatement(entry, caller, incomeTool(IncomeStatementDTO.builder()
                        .startYear(2026).startMonth(5).endYear(2026).endMonth(5)
                        .totalRevenue(ASSETS).totalCost(BigDecimal.ONE).totalExpense(BigDecimal.ZERO)
                        .grossProfit(new BigDecimal("34567.89")).netProfit(new BigDecimal("23456.78"))
                        .grossMarginStatus(IncomeStatementDTO.GrossMarginStatus.CALCULABLE).build()),
                "{\"startYear\":2026,\"startMonth\":5}", "totalRevenue", caller.incomeViewerAmount);
        checkStatement(entry, caller, cashTool(ASSETS), "{\"startYear\":2026,\"startMonth\":5,\"endMonth\":6}",
                "operatingNetCashFlow", true);
    }

    private void checkStatement(Entry entry, Caller caller, AbstractBusinessTool tool, String args,
                                String amountKey, boolean amountVisible) throws Exception {
        PriceSensitiveContext.clear();
        IntentExecuteResponse toolReply = execute(tool, args, caller);
        boolean toolAmount = !(tool instanceof IncomeStatementQueryTool) || caller.incomeToolAmount;
        assertThat(toolReply.getMessage().contains(ASSETS.toPlainString())).isEqualTo(toolAmount);
        if (caller == Caller.NULL_VIEWER) {
            PriceSensitiveContext.clear();
        }
        IntentExecuteResponse result = replyAtExit(entry, caller, toolReply);
        JsonNode data = visibleData(result);
        assertThat(data.path("scopeApplied").asBoolean()).isEqualTo(caller == Caller.ROW_SCOPED
                && (!(tool instanceof IncomeStatementQueryTool) || caller.incomeToolAmount));
        assertThat(data.path(amountKey).isNumber()).as("%s %s masked field", caller, amountKey)
                .isEqualTo(amountVisible);
        assertThat(result.getFormattedText()).contains("2026-05").doesNotEndWith(" / ");
        if (tool instanceof CashflowStatementQueryTool) {
            assertThat(result.getFormattedText()).contains("2026-05 至 2026-06");
        }
        assertThat(amountsIn(result.getFormattedText()).stream().anyMatch(n -> n.compareTo(ASSETS) == 0))
                .as("%s %s formatted amount", caller, amountKey).isEqualTo(amountVisible);
        if (!amountVisible) {
            assertThat(result.getFormattedText()).contains("没有可显示的金额").doesNotContain("暂无", "¥");
        }
        if (tool instanceof IncomeStatementQueryTool) {
            assertThat(numericMatches(PERCENT, result.getFormattedText()).isEmpty()).isEqualTo(!amountVisible);
        }
        assertAmountSubset(result);
    }

    @ParameterizedTest
    @EnumSource(Entry.class)
    void balanceEmptyZeroAndNullRemainDistinct(Entry entry) throws Exception {
        for (BigDecimal total : new BigDecimal[]{null, BigDecimal.ZERO}) {
            IntentExecuteResponse empty = execute(balanceTool(total, false), "{\"year\":2026,\"month\":5}",
                    Caller.FINANCE_MANAGER);
            assertThat(empty.getMessage()).isEqualTo("2026-05 暂无资产负债表数据。");
            IntentExecuteResponse result = replyAtExit(entry, Caller.FINANCE_MANAGER, empty);
            assertThat(result.getFormattedText()).isEqualTo("2026-05 暂无资产负债表数据。");
            assertThat(visibleData(result).path("noPostedData").asBoolean()).isTrue();
            assertAmountSubset(result);
        }
        IntentExecuteResponse rowlessNonzero = execute(balanceTool(ASSETS, false), "{\"year\":2026,\"month\":5}",
                Caller.FINANCE_MANAGER);
        IntentExecuteResponse nonzeroResult = replyAtExit(entry, Caller.FINANCE_MANAGER, rowlessNonzero);
        assertThat(visibleData(nonzeroResult).has("noPostedData")).isFalse();
        assertThat(nonzeroResult.getFormattedText()).contains("总资产 ¥123,456.78").doesNotContain("暂无");
        assertAmountSubset(nonzeroResult);
        for (BigDecimal total : new BigDecimal[]{null, BigDecimal.ZERO}) {
            IntentExecuteResponse withRow = execute(balanceTool(total, true), "{\"year\":2026,\"month\":5}",
                    Caller.FINANCE_MANAGER);
            IntentExecuteResponse result = replyAtExit(entry, Caller.FINANCE_MANAGER, withRow);
            assertThat(visibleData(result).has("noPostedData")).isFalse();
            assertThat(result.getFormattedText()).contains("总负债 ¥0.00", "所有者权益 ¥0.00")
                    .doesNotContain("暂无", "¥null").doesNotEndWith(" / ");
            assertThat(result.getFormattedText().contains("总资产 ¥0.00")).isEqualTo(total != null);
            assertAmountSubset(result);
        }
    }

    static Stream<Arguments> emptyStatementsAtExits() {
        return Stream.of(Entry.values()).flatMap(entry -> Stream.of(
                        "INCOME_STATEMENT_QUERY", "BALANCE_SHEET_QUERY", "CASHFLOW_STATEMENT_QUERY")
                .flatMap(code -> Stream.of(false, true).map(empty -> Arguments.of(entry, code, empty))));
    }

    @ParameterizedTest
    @EnumSource(Entry.class)
    void postedDataMarkerDistinguishesEmptyIncomeFromZeroAmounts(Entry entry) throws Exception {
        IncomeStatementQueryTool tool = incomeTool(IncomeStatementDTO.builder()
                .startYear(2026).startMonth(5).endYear(2026).endMonth(5)
                .totalRevenue(BigDecimal.ZERO).totalCost(BigDecimal.ZERO).totalExpense(BigDecimal.ZERO)
                .netProfit(BigDecimal.ZERO).build());
        IntentExecuteResponse reply = execute(tool, "{\"startYear\":2026,\"startMonth\":5}", Caller.FINANCE_MANAGER);
        assertThat(reply.getMessage()).contains("暂无已过账的利润表数据");
        IntentExecuteResponse result = replyAtExit(entry, Caller.FINANCE_MANAGER, reply);
        assertThat(visibleData(result).path("noPostedData").asBoolean()).isTrue();
        assertThat(visibleData(result).path("totalRevenue").decimalValue()).isEqualByComparingTo("0");
        assertThat(result.getFormattedText()).contains("2026-05", "暂无利润表数据").doesNotContain("¥");
        assertAmountSubset(result);
    }

    @ParameterizedTest
    @MethodSource("emptyStatementsAtExits")
    void shortEmptyRepliesSurviveBothFallbacks(Entry entry, String code, boolean noPostedData) throws Exception {
        String staleMessage = "报表原始正文包含金额 ¥987654.32，最终格式化回复不得采用该原始正文。";
        IntentExecuteResponse reply = IntentExecuteResponse.builder().status("SUCCESS")
                .intentCode(code).intentCategory("ANALYSIS").message(staleMessage)
                .resultData(Map.of("data", noPostedData ? Map.of("noPostedData", true) : Map.of())).build();
        IntentExecuteResponse result = replyAtExit(entry, Caller.NULL_VIEWER, reply);

        String name = switch (code) {
            case "INCOME_STATEMENT_QUERY" -> "利润表";
            case "BALANCE_SHEET_QUERY" -> "资产负债表";
            default -> "现金流量表";
        };
        assertThat(result.getMessage()).isEqualTo(staleMessage);
        assertThat(result.getFormattedText()).hasSizeGreaterThanOrEqualTo(15).isEqualTo(noPostedData
                ? "当前会计期间 暂无" + name + "数据。"
                : "当前会计期间 " + name + "：没有可显示的金额。");
        assertAmountSubset(result);
    }

    private IntentExecuteResponse replyAtExit(Entry entry, Caller caller, IntentExecuteResponse reply) throws Exception {
        Harness harness = new Harness(entry);
        harness.formatter = formatter;
        harness.priceView = priceView;
        String code = reply.getIntentCode();
        String tool = code.toLowerCase(java.util.Locale.ROOT);
        AIIntentConfig intent = harness.intent(code, "财务报表", tool, "LOW", ToolExecutor.AccessMode.READ);
        intent.setIntentCategory("ANALYSIS");
        when(harness.permissionGate.check(intent, caller.viewer(), caller.role))
                .thenReturn(IntentPermissionGate.PermissionCheck.allowed());
        harness.toolReturns(reply);
        ResultEmitter wire = entry == Entry.SSE ? new ResultEmitter() : null;
        if (entry == Entry.SSE && caller.viewer() == null) {
            // SSE rejects a missing principal at admission. Exercise its real successful-result
            // finalizer directly for the distinct case of a missing viewer on an existing result.
            SseStreamingService sse = harness.sse();
            try {
                doCallRealMethod().when(sse).sendSseEvent(wire, "result", reply);
                ReflectionTestUtils.invokeMethod(sse, "applySharedResultSteps",
                        reply, intent, tool, FACTORY, null);
                sse.sendSseEvent(wire, "result", reply);
                return wire.readResult();
            } finally {
                sse.destroy();
            }
        }
        AuthenticatedActor actor = caller.platformActor();
        if (actor == null && caller.viewer() != null) {
            actor = new AuthenticatedActor(AuthenticatedActorType.FACTORY_USER, caller.userId, FACTORY, caller.role);
        }
        try (var ignored = SecurityUtils.trustedUserIdScope(caller.viewer())) {
            IntentExecuteResponse result = harness.send(IntentExecuteRequest.builder()
                    .intentCode(code).userInput("请查看财务报表").build(), caller.viewer(), caller.role, actor, wire);
            assertThat(harness.executedIntents).containsExactly(code);
            assertThat(result.getStatus()).isEqualTo("SUCCESS");
            return wire == null ? result : wire.readResult();
        } finally {
            if (harness.sse != null) harness.sse.destroy();
        }
    }

    private final class ResultEmitter extends SseEmitter {
        private final List<String> resultPayloads = new ArrayList<>();

        @Override
        public void send(SseEventBuilder builder) {
            var event = builder.build();
            if (event.stream().anyMatch(item -> String.valueOf(item.getData()).contains("event:result\n"))) {
                event.stream().map(SseEmitter.DataWithMediaType::getData)
                        .filter(item -> item instanceof String s && s.startsWith("{"))
                        .map(String.class::cast).forEach(resultPayloads::add);
            }
        }

        IntentExecuteResponse readResult() throws Exception {
            assertThat(resultPayloads).hasSize(1);
            return mapper.readValue(resultPayloads.getFirst(), IntentExecuteResponse.class);
        }
    }

    private JsonNode visibleData(IntentExecuteResponse response) {
        return mapper.valueToTree(response.getResultData()).path("data");
    }

    private static List<BigDecimal> amountsIn(String text) {
        return numericMatches(CURRENCY, text);
    }

    private static List<BigDecimal> numericMatches(Pattern pattern, String text) {
        return pattern.matcher(text).results()
                .map(match -> new BigDecimal(match.group(1).replace(",", ""))).toList();
    }

    private void assertAmountSubset(IntentExecuteResponse response) {
        assertThat(response.getFormattedText()).isNotBlank();
        JsonNode data = visibleData(response);
        List<BigDecimal> visible = MONEY_KEYS.stream().map(data::path)
                .filter(JsonNode::isNumber).map(JsonNode::decimalValue).toList();
        assertThat(amountsIn(response.getFormattedText())).allSatisfy(amount ->
                assertThat(visible).as("visible data for %s", response.getFormattedText())
                        .anyMatch(n -> n.compareTo(amount) == 0));
        List<BigDecimal> ratios = Stream.of(data.path("grossMarginPercent"), data.path("netMarginPercent"))
                .filter(JsonNode::isNumber).map(JsonNode::decimalValue).toList();
        assertThat(numericMatches(PERCENT, response.getFormattedText())).allSatisfy(ratio ->
                assertThat(ratios).anyMatch(n -> n.compareTo(ratio) == 0));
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
        when(service.generate(FACTORY, 2026, 5, 2026, 6)).thenReturn(CashFlowDTO.builder()
                .startYear(2026).startMonth(5).endYear(2026).endMonth(6)
                .operatingNetCashFlow(amount).investingNetCashFlow(BigDecimal.ZERO)
                .financingNetCashFlow(BigDecimal.ZERO).netIncreaseInCash(amount).endingCash(amount).build());
        ReflectionTestUtils.setField(tool, "cashFlowService", service);
        return tool;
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

    private static User user(long id, String role) {
        User user = new User();
        user.setId(id);
        user.setFactoryId(FACTORY);
        user.setRoleCode(role);
        user.setIsActive(true);
        return user;
    }
}
