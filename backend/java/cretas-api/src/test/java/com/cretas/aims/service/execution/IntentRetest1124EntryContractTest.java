package com.cretas.aims.service.execution;

import com.cretas.aims.ai.client.F006BossQuestionClient;
import com.cretas.aims.ai.tool.AbstractBusinessTool;
import com.cretas.aims.ai.tool.ToolExecutor;
import com.cretas.aims.ai.tool.ToolRbacEnforcer;
import com.cretas.aims.ai.tool.impl.factorycatalog.ProductSalesRankingTool;
import com.cretas.aims.ai.tool.impl.material.MaterialBatchQueryTool;
import com.cretas.aims.config.ColloquialMappings;
import com.cretas.aims.config.IntentKnowledgeBase.QuestionType;
import com.cretas.aims.config.TimeNormalizationRules;
import com.cretas.aims.dto.ai.IntentExecuteRequest;
import com.cretas.aims.dto.common.PageRequest;
import com.cretas.aims.dto.common.PageResponse;
import com.cretas.aims.dto.conversation.ConversationContext;
import com.cretas.aims.dto.intent.IntentMatchResult;
import com.cretas.aims.dto.material.MaterialBatchListFilter;
import com.cretas.aims.repository.FactoryEntityDirectoryRepository;
import com.cretas.aims.repository.intent.FlywheelMasterDataRepository;
import com.cretas.aims.repository.inventory.SalesOrderItemRepository.SalesRankingRow;
import com.cretas.aims.security.AuthenticatedActor;
import com.cretas.aims.security.AuthenticatedActorType;
import com.cretas.aims.service.MaterialBatchService;
import com.cretas.aims.service.entity.FactoryEntityResolver;
import com.cretas.aims.service.impl.QueryPreprocessorServiceImpl;
import com.cretas.aims.service.impl.ResultFormatterServiceImpl;
import com.cretas.aims.service.intent.catalog.ProductSalesRankingService;
import com.fasterxml.jackson.databind.ObjectMapper;
import okhttp3.OkHttpClient;
import okhttp3.mockwebserver.MockResponse;
import okhttp3.mockwebserver.MockWebServer;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.web.servlet.mvc.method.annotation.SseEmitter;

import java.time.YearMonth;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Optional;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyMap;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.doReturn;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class IntentRetest1124EntryContractTest {
    private static final String FACTORY = "F006";
    private final ObjectMapper mapper = new ObjectMapper().findAndRegisterModules();

    @ParameterizedTest
    @ValueSource(strings = {"鲜牛腱", "不存在测试料ZZRET1124"})
    void materialArchiveUsesTheSpokenName(String name) throws Exception {
        var h = harness();
        var directory = mock(FactoryEntityDirectoryRepository.class);
        when(directory.findMaterialRows(FACTORY)).thenReturn(List.of(
                new Object[]{"M1", "鲜牛腱", "RM-01", "肉类", "kg", true},
                new Object[]{"M2", "食品盒", "RM-02", "包装", "个", true}));
        var batchService = mock(MaterialBatchService.class);
        var resolver = new FactoryEntityResolver(directory, mock(FlywheelMasterDataRepository.class));
        var tool = new MaterialBatchQueryTool();
        ReflectionTestUtils.setField(tool, "entityResolver", resolver);
        ReflectionTestUtils.setField(tool, "materialBatchService", batchService);
        register(h, "MATERIAL_BATCH_QUERY", "原料批次查询", tool);
        h.chatReplies("请搜索物料编码 ZZRET1124。");

        var response = h.send(request("查一下物料" + name + "的档案"));

        verify(directory).findMaterialRows(FACTORY);
        verifyNoInteractions(batchService);
        assertThat(response.getIntentCode()).isEqualTo("MATERIAL_BATCH_QUERY");
        assertThat(response.getMessage()).contains(name).doesNotContain("食品盒", "请搜索物料编码");
        if ("鲜牛腱".equals(name)) {
            assertThat(response.getMessage()).contains("RM-01", "kg");
        } else {
            assertThat(response.getMessage()).contains("本厂没有找到");
        }
        assertThat(h.llmChatCalls()).isZero();
    }

    @Test
    void aNamedStockQueryFiltersBatchesBeforePaging() throws Exception {
        var h = harness();
        var directory = mock(FactoryEntityDirectoryRepository.class);
        when(directory.findMaterialRows(FACTORY)).thenReturn(List.<Object[]>of(
                new Object[]{"M1", "鲜牛腱", "RM-01", "肉类", "kg", true}));
        var resolver = new FactoryEntityResolver(directory, mock(FlywheelMasterDataRepository.class));
        var batches = mock(MaterialBatchService.class);
        when(batches.getMaterialBatchList(eq(FACTORY), any(PageRequest.class), any(MaterialBatchListFilter.class)))
                .thenReturn(PageResponse.of(List.of(), 1, 20, 0L));
        var filter = new MaterialBatchListFilter("M1", null, null);
        var tool = new MaterialBatchQueryTool();
        ReflectionTestUtils.setField(tool, "materialBatchService", batches);
        ReflectionTestUtils.setField(tool, "entityResolver", resolver);
        var configured = register(h, "MATERIAL_BATCH_QUERY", "原料批次查询", tool);
        String input = "查看物料鲜牛腱的库存";
        h.recognizerAnswers(IntentMatchResult.builder().userInput(input).bestMatch(configured)
                .matchMethod(IntentMatchResult.MatchMethod.LLM).confidence(0.99)
                .questionType(QuestionType.OPERATIONAL_COMMAND).build());

        var result = h.send(request(input));

        assertThat(result.getStatus()).isEqualTo("SUCCESS");
        verify(batches).getMaterialBatchList(eq(FACTORY), any(PageRequest.class), eq(filter));
    }

    @Test
    void quantityRankingOffersTheAmountRankingForTheSamePeriod() throws Exception {
        var h = harness();
        var rankings = mock(ProductSalesRankingService.class);
        YearMonth month = YearMonth.now();
        var top = mock(SalesRankingRow.class);
        when(top.getProductName()).thenReturn("酱卤牛肉");
        when(rankings.rank(FACTORY, month.atDay(1), month.atEndOfMonth())).thenReturn(List.of(top));
        register(h, "PRODUCT_PRODUCT_SALES_RANKING", "产品销售排行", new ProductSalesRankingTool(rankings));

        var result = h.send(request("本月产品销售排行按销售数量排，不按金额，有哪些？"));

        verify(rankings).rank(FACTORY, month.atDay(1), month.atEndOfMonth());
        assertThat(result.getIntentCode()).isEqualTo("PRODUCT_PRODUCT_SALES_RANKING");
        assertThat(result.getFormattedText()).contains("暂时只能按金额排", "销售数量", "酱卤牛肉")
                .doesNotContain("不限时间");
        assertThat(mapper.writeValueAsString(result.getResultData())).contains("酱卤牛肉", "appliedTimeRange");
    }

    @ParameterizedTest
    @ValueSource(strings = {"为什么利润下降", "你觉得我们厂怎么样"})
    void upstreamTimeoutYieldsOneReadableTerminalResult(String question) throws Exception {
        var h = harness();
        long userId = 1707L;
        String role = "factory_super_admin";
        var actor = new AuthenticatedActor(AuthenticatedActorType.FACTORY_USER, userId, FACTORY, role);
        String session = "timeout-test-session";
        h.streamMemory = h.memory;
        when(h.memory.getOrCreateContext(FACTORY, userId, session)).thenReturn(
                ConversationContext.builder().factoryId(FACTORY).userId(userId).sessionId(session).build());
        doReturn(QuestionType.OPERATIONAL_COMMAND).when(h.knowledgeBase).detectQuestionType(question);
        h.recognizerAnswers(IntentMatchResult.builder().userInput(question).confidence(0.0)
                .matchMethod(IntentMatchResult.MatchMethod.NONE).questionType(QuestionType.GENERAL_QUESTION).build());
        try (var upstream = new MockWebServer()) {
            upstream.enqueue(new MockResponse().setHeader("Content-Type", "text/event-stream")
                    .setBody("data: {\"type\":\"error\",\"code\":\"MINI_TIMEOUT\"}\n\n"));
            h.miniClient = new F006BossQuestionClient(upstream.url("/").toString(), "test-only", true,
                    new OkHttpClient(), mapper);
            h.build();
            var terminal = new ArrayList<String>();
            var terminalBodies = new ArrayList<Object>();
            doAnswer(invocation -> {
                String event = invocation.getArgument(1);
                if (List.of("result", "complete", "error", "token").contains(event)) {
                    terminal.add(event);
                    terminalBodies.add(invocation.getArgument(2));
                }
                return null;
            }).when(h.sse).sendSseEvent(any(), anyString(), any());
            try (var ignored = AuthenticatedActor.trustedAsyncScope(actor)) {
                ReflectionTestUtils.invokeMethod(h.sse, "executeStreamAsync", mock(SseEmitter.class), FACTORY,
                        IntentExecuteRequest.builder().userInput(question).sessionId(session).build(),
                        userId, role, new F006BossQuestionClient.Cancellation());
            }
            assertThat(upstream.getRequestCount()).isEqualTo(1);
            assertThat(terminal).containsExactly("result", "complete");
            String body = mapper.writeValueAsString(terminalBodies);
            assertThat(body).contains("超时", "fullContent").doesNotContain("销售额 ¥", "MINI_TIMEOUT");
            assertThat(h.llmChatCalls()).isZero();
        }
    }

    private StreamTurnCollectorEntryParityContractTest.Harness harness() {
        var h = new StreamTurnCollectorEntryParityContractTest.Harness(StreamTurnCollectorEntryParityContractTest.Entry.STREAM);
        h.useRealDispatch();
        when(h.priceView.maskedViewFor(any(), any())).thenAnswer(invocation -> invocation.getArgument(0));
        var rbac = mock(ToolRbacEnforcer.class);
        when(rbac.check(any(), anyMap())).thenReturn(ToolRbacEnforcer.Decision.allow());
        ReflectionTestUtils.setField(h.toolDispatch, "toolRbacEnforcer", rbac);
        var formatter = new ResultFormatterServiceImpl();
        ReflectionTestUtils.setField(formatter, "priceView", h.priceView);
        when(h.formatter.formatAndSet(any(), any())).thenAnswer(
                invocation -> formatter.formatAndSet(invocation.getArgument(0), invocation.getArgument(1)));
        var preprocessor = new QueryPreprocessorServiceImpl(new TimeNormalizationRules(), new ColloquialMappings(),
                null, null, mapper, null, null);
        ReflectionTestUtils.setField(h.toolDispatch, "queryPreprocessorService", preprocessor);
        return h;
    }

    private com.cretas.aims.entity.config.AIIntentConfig register(
            StreamTurnCollectorEntryParityContractTest.Harness h, String code, String name, AbstractBusinessTool tool) {
        var config = h.intent(code, name, tool.getToolName(), ToolExecutor.AccessMode.READ);
        ReflectionTestUtils.setField(tool, "objectMapper", mapper);
        when(h.toolRegistry.getExecutor(tool.getToolName())).thenReturn(Optional.of(tool));
        return config;
    }

    private static IntentExecuteRequest request(String input) {
        return IntentExecuteRequest.builder().userInput(input).build();
    }
}
