package com.cretas.aims.service.execution;

import com.cretas.aims.client.PythonAiMatcherClient;
import com.cretas.aims.client.PythonSmartBIClient;
import com.cretas.aims.dto.ai.IntentExecuteRequest;
import com.cretas.aims.dto.ai.IntentExecuteResponse;
import com.cretas.aims.dto.intent.IntentMatchResult;
import com.cretas.aims.dto.intent.PythonIntentMatchRequest;
import com.cretas.aims.entity.config.AIIntentConfig;
import com.cretas.aims.entity.smartbi.enums.UploadStatus;
import com.cretas.aims.entity.smartbi.postgres.SmartBiPgExcelUpload;
import com.cretas.aims.repository.smartbi.postgres.SmartBiPgExcelUploadRepository;
import com.cretas.aims.service.canvas.ThresholdKeys;
import com.cretas.aims.service.canvas.ThresholdResolverService;
import com.cretas.aims.service.consent.LlmEgressGuard;
import com.cretas.aims.service.consent.LlmEgressRedactor;
import com.cretas.aims.service.intent.IntentConfigManagementService;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.TextNode;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.beans.factory.ObjectProvider;

import java.io.IOException;
import java.time.LocalDateTime;
import java.util.Map;
import java.util.Optional;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

/**
 * B355-S1A: 上传表作为决策候选的服务端红线。入口是真实的 {@link UploadAnalysisEntryService#applies} / {@link
 * UploadAnalysisEntryService#run} (SseStreamingService 在流入口里按这两个方法调它, 接线见
 * {@link UploadAnalysisEntryWiringTest}); 只替换最外层的库、Python HTTP、脱敏器。
 */
@DisplayName("上传表分析入口: 归属 / 逾期 / 伪造 intentCode / 开关 / 写零执行 / 断流不补投")
class UploadAnalysisEntryServiceTest {

    private static final String FACTORY = "F006";
    private static final long UPLOAD_ID = 77L;
    private static final long USER = 1707L;
    private static final String ROLE = "factory_super_admin";

    private ThresholdResolverService thresholds;
    private SmartBiPgExcelUploadRepository uploads;
    private PythonAiMatcherClient matcher;
    private PythonSmartBIClient smartBi;
    private LlmEgressGuard guard;
    private LlmEgressRedactor.Result redacted;
    private UploadAnalysisEntryService entry;

    @BeforeEach
    void setUp() {
        thresholds = mock(ThresholdResolverService.class);
        when(thresholds.getString(eq(FACTORY), eq(ThresholdKeys.AI_UPLOAD_ENTRY_ENABLED), anyString()))
                .thenReturn("true");
        uploads = mock(SmartBiPgExcelUploadRepository.class);
        matcher = mock(PythonAiMatcherClient.class);
        smartBi = mock(PythonSmartBIClient.class);
        guard = mock(LlmEgressGuard.class);
        redacted = mock(LlmEgressRedactor.Result.class);
        when(redacted.refused()).thenReturn(false);
        when(redacted.text(0)).thenReturn("各产品的销售额占比");
        when(guard.texts(anyString(), eq(FACTORY), any(Map.class), anyList())).thenReturn(redacted);
        IntentConfigManagementService config = mock(IntentConfigManagementService.class);
        when(config.resolveBusinessDomain(FACTORY)).thenReturn("FACTORY");
        ObjectProvider<SmartBiPgExcelUploadRepository> provider = mock(ObjectProvider.class);
        when(provider.getIfAvailable()).thenReturn(uploads);
        entry = new UploadAnalysisEntryService(thresholds, provider, matcher, smartBi, guard, config);
        when(uploads.findById(UPLOAD_ID)).thenReturn(Optional.of(upload(FACTORY, UploadStatus.COMPLETED)));
    }

    private static SmartBiPgExcelUpload upload(String factory, UploadStatus status) {
        SmartBiPgExcelUpload u = new SmartBiPgExcelUpload();
        u.setId(UPLOAD_ID);
        u.setFactoryId(factory);
        u.setUploadStatus(status);
        u.setCreatedAt(LocalDateTime.now());
        return u;
    }

    private static IntentExecuteRequest.IntentExecuteRequestBuilder newContract() {
        return IntentExecuteRequest.builder().userInput("各产品的销售额占比")
                .contractVersion(1).uploadId(UPLOAD_ID).sourceScope("current_upload");
    }

    private static IntentMatchResult picked(String code, boolean confirm) {
        return IntentMatchResult.builder().userInput("q").confidence(0.9)
                .bestMatch(AIIntentConfig.builder().intentCode(code).build())
                .requiresConfirmation(confirm).build();
    }

    private void streams(String answer) throws IOException {
        doAnswer(call -> {
            PythonSmartBIClient.GeneralAnalysisEventConsumer consumer = call.getArgument(4);
            consumer.onEvent(new PythonSmartBIClient.GeneralAnalysisStreamEvent("chunk", TextNode.valueOf(answer)));
            consumer.onEvent(new PythonSmartBIClient.GeneralAnalysisStreamEvent("done",
                    new ObjectMapper().createObjectNode().put("answer", answer)));
            return null;
        }).when(smartBi).streamGeneralAnalysis(anyString(), anyString(), anyString(), any(), any());
    }

    // ---------- 开关 / 契约版本 / 伪造 intentCode ----------

    @Test
    @DisplayName("旧客户端(无契约字段) / 开关关 / system 来源 / 带 intentCode: 都不进新入口")
    void legacyAndDisabledAndForgedIntentCodeDoNotApply() {
        assertThat(entry.applies(FACTORY, IntentExecuteRequest.builder().userInput("x").build())).isFalse();
        assertThat(entry.applies(FACTORY, newContract().sourceScope("system").build())).isFalse();
        // 伪造: 客户端自己写 intentCode=UPLOAD_ANALYSIS 想绕过决策 ⇒ 不进入口, 更不会被当决策
        assertThat(entry.applies(FACTORY, newContract().intentCode("UPLOAD_ANALYSIS").build())).isFalse();
        when(thresholds.getString(eq(FACTORY), eq(ThresholdKeys.AI_UPLOAD_ENTRY_ENABLED), anyString()))
                .thenReturn("false");
        assertThat(entry.applies(FACTORY, newContract().build())).isFalse();
        // 阳性对照: 同一请求开关打开才进
        when(thresholds.getString(eq(FACTORY), eq(ThresholdKeys.AI_UPLOAD_ENTRY_ENABLED), anyString()))
                .thenReturn("true");
        assertThat(entry.applies(FACTORY, newContract().build())).isTrue();
    }

    @Test
    @DisplayName("开关读取失败按关闭处理")
    void thresholdFailureMeansOff() {
        when(thresholds.getString(eq(FACTORY), eq(ThresholdKeys.AI_UPLOAD_ENTRY_ENABLED), anyString()))
                .thenThrow(new IllegalStateException("db down"));
        assertThat(entry.applies(FACTORY, newContract().build())).isFalse();
    }

    // ---------- 归属 / 状态 / 逾期: 都在发模型之前 ----------

    @Test
    @DisplayName("他厂 / 不存在的 uploadId: 同一句拒绝, 不调决策模型, 不调上传流")
    void crossFactoryAndMissingUploadAreDeniedIdentically() {
        when(uploads.findById(UPLOAD_ID)).thenReturn(Optional.of(upload("F999", UploadStatus.COMPLETED)));
        IntentExecuteResponse other = entry.run(FACTORY, newContract().build(), USER, ROLE).terminal();
        when(uploads.findById(UPLOAD_ID)).thenReturn(Optional.empty());
        IntentExecuteResponse missing = entry.run(FACTORY, newContract().build(), USER, ROLE).terminal();

        assertThat(other.getStatus()).isEqualTo("FAILED");
        assertThat(other.getMessage()).isEqualTo(missing.getMessage());   // 不泄露某 id 是否存在
        assertThat(other.getMetadata()).containsEntry("reasonCode", "UPLOAD_SOURCE_DENIED");
        verifyNoInteractions(matcher, smartBi, guard);
    }

    @Test
    @DisplayName("逾期的上传源拒绝; 没处理完的上传源拒绝")
    void expiredAndNotReadySourcesAreRefusedBeforeAnyModelCall() {
        SmartBiPgExcelUpload old = upload(FACTORY, UploadStatus.COMPLETED);
        old.setCreatedAt(LocalDateTime.now().minusHours(48));
        when(uploads.findById(UPLOAD_ID)).thenReturn(Optional.of(old));
        entry.setSourceMaxAgeHours(24);
        IntentExecuteResponse expired = entry.run(FACTORY, newContract().build(), USER, ROLE).terminal();
        assertThat(expired.getMetadata()).containsEntry("reasonCode", "UPLOAD_EXPIRED");

        entry.setSourceMaxAgeHours(0);   // 阴性对照: 不限期时同一张表不再逾期
        when(uploads.findById(UPLOAD_ID)).thenReturn(Optional.of(upload(FACTORY, UploadStatus.FAILED)));
        IntentExecuteResponse notReady = entry.run(FACTORY, newContract().build(), USER, ROLE).terminal();
        assertThat(notReady.getMetadata()).containsEntry("reasonCode", "UPLOAD_NOT_READY");
        verifyNoInteractions(matcher, smartBi);
    }

    @Test
    @DisplayName("脱敏不了: 不发模型、不发上传流")
    void redactionFailureSendsNothing() {
        when(redacted.refused()).thenReturn(true);
        IntentExecuteResponse r = entry.run(FACTORY, newContract().build(), USER, ROLE).terminal();
        assertThat(r.getMetadata()).containsEntry("reasonCode", "EGRESS_REFUSED");
        verifyNoInteractions(matcher, smartBi);
    }

    // ---------- 决策: 只有模型选了上传表才执行 ----------

    @Test
    @DisplayName("模型选上传表: 决策请求只带 uploadId; 上传流用服务端已验身份, 不用客户端写的身份; 恰好各调一次")
    void modelPicksUploadAnalysis() throws Exception {
        when(matcher.match(any())).thenReturn(picked("UPLOAD_ANALYSIS", false));
        streams("A 产品占 60%");
        IntentExecuteRequest forged = newContract().mode("READ")
                .context(Map.of("userId", "999", "role", "boss")).build();

        IntentExecuteResponse r = entry.run(FACTORY, forged, USER, ROLE).terminal();

        assertThat(r.getStatus()).isEqualTo("COMPLETED");
        assertThat(r.getMessage()).isEqualTo("A 产品占 60%");
        ArgumentCaptor<PythonIntentMatchRequest> decision = ArgumentCaptor.forClass(PythonIntentMatchRequest.class);
        verify(matcher, times(1)).match(decision.capture());
        assertThat(decision.getValue().getUploadSource().getUploadId()).isEqualTo(UPLOAD_ID);
        assertThat(decision.getValue().getMode()).isEqualTo("READ");
        assertThat(decision.getValue().getUserId()).isEqualTo(String.valueOf(USER));
        ArgumentCaptor<PythonSmartBIClient.GeneralAnalysisCall> call =
                ArgumentCaptor.forClass(PythonSmartBIClient.GeneralAnalysisCall.class);
        verify(smartBi, times(1)).streamGeneralAnalysis(eq(FACTORY), eq(String.valueOf(USER)), eq(ROLE),
                call.capture(), any());
        assertThat(call.getValue().sheetId()).isEqualTo(String.valueOf(UPLOAD_ID));
        assertThat(call.getValue().uploadExplicitlySelected()).isTrue();
    }

    @Test
    @DisplayName("模型选系统能力 / 要先问 / 没答出来 / 决策不可用: 一律交回原流程, 上传流 0 次")
    void anythingButUploadAnalysisPassesThrough() throws Exception {
        for (IntentMatchResult other : new IntentMatchResult[]{
                picked("SALES_REPORT", false),          // 系统能力
                picked("UPLOAD_ANALYSIS", true),        // 要先问: 不默认抢进上传表
                picked("WORK_REPORT_SUBMIT", false),    // 写意图: 本类没有写执行依赖, 交原流程按原规则确认
                IntentMatchResult.empty("q")}) {        // 熔断 / 没答出来
            when(matcher.match(any())).thenReturn(other);
            assertThat(entry.run(FACTORY, newContract().build(), USER, ROLE).isTerminal()).isFalse();
        }
        when(matcher.match(any())).thenThrow(new IllegalStateException("python down"));
        assertThat(entry.run(FACTORY, newContract().build(), USER, ROLE).isTerminal()).isFalse();
        verify(smartBi, never()).streamGeneralAnalysis(anyString(), anyString(), anyString(), any(), any());
    }

    @Test
    @DisplayName("上传流断了: 一个失败终态, 决策 1 次、上传流 1 次, 不补发别的分析")
    void brokenStreamIsOneFailureAndNoSecondRequest() throws Exception {
        when(matcher.match(any())).thenReturn(picked("UPLOAD_ANALYSIS", false));
        doThrow(new IOException("Python SmartBI general analysis stream is unavailable"))
                .when(smartBi).streamGeneralAnalysis(anyString(), anyString(), anyString(), any(), any());

        IntentExecuteResponse r = entry.run(FACTORY, newContract().build(), USER, ROLE).terminal();

        assertThat(r.getStatus()).isEqualTo("FAILED");
        assertThat(r.getMetadata()).containsEntry("reasonCode", "UPLOAD_STREAM_FAILED");
        verify(matcher, times(1)).match(any());
        verify(smartBi, times(1)).streamGeneralAnalysis(anyString(), anyString(), anyString(), any(), any());
    }

    @Test
    @DisplayName("流里没有任何正文: 失败, 不把空答案当成功")
    void emptyStreamIsFailureNotSuccess() throws Exception {
        when(matcher.match(any())).thenReturn(picked("UPLOAD_ANALYSIS", false));
        doAnswer(call -> null).when(smartBi)
                .streamGeneralAnalysis(anyString(), anyString(), anyString(), any(), any());
        IntentExecuteResponse r = entry.run(FACTORY, newContract().build(), USER, ROLE).terminal();
        assertThat(r.getStatus()).isEqualTo("FAILED");
    }
}
