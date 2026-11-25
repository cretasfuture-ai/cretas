package com.cretas.aims.service.execution;

import com.cretas.aims.controller.AIIntentConfigController;
import com.cretas.aims.dto.ai.IntentExecuteRequest;
import com.cretas.aims.service.IntentExecutorService;
import com.cretas.aims.utils.JwtUtil;
import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.servlet.http.HttpServletRequest;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.web.servlet.mvc.method.annotation.SseEmitter;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/** B355-S1A 接线: 契约字段从控制器的 JSON 进来; 流入口真的在 SseStreamingService 里调用新入口。 */
@DisplayName("上传表入口接线: 控制器收契约字段 / 流入口调用入口服务")
class UploadAnalysisEntryWiringTest {

    private static final ObjectMapper JSON = new ObjectMapper();

    private IntentExecuteRequest postedToController(String body) throws Exception {
        JwtUtil jwt = mock(JwtUtil.class);
        when(jwt.getUserIdFromToken("t")).thenReturn(77L);
        when(jwt.getRoleFromToken("t")).thenReturn("factory_super_admin");
        HttpServletRequest http = mock(HttpServletRequest.class);
        when(http.getHeader("Authorization")).thenReturn("Bearer t");
        IntentExecutorService executor = mock(IntentExecutorService.class);
        when(executor.executeStream(any(), any(), any(), any())).thenReturn(new SseEmitter());
        AIIntentConfigController controller = new AIIntentConfigController(null, executor, null, null, null, jwt, null);
        controller.executeIntentStream("F006", JSON.readValue(body, IntentExecuteRequest.class), http);
        ArgumentCaptor<IntentExecuteRequest> seen = ArgumentCaptor.forClass(IntentExecuteRequest.class);
        verify(executor).executeStream(org.mockito.ArgumentMatchers.eq("F006"), seen.capture(),
                org.mockito.ArgumentMatchers.eq(77L), org.mockito.ArgumentMatchers.eq("factory_super_admin"));
        return seen.getValue();
    }

    @Test
    @DisplayName("新契约字段原样到达流入口; 旧请求体三个字段都是 null; 客户端的 intentCode 不被控制器改写成决策")
    void contractFieldsReachTheStreamEntry() throws Exception {
        IntentExecuteRequest legacy = postedToController("{\"userInput\":\"各产品的销售额占比\"}");
        assertThat(legacy.getContractVersion()).isNull();
        assertThat(legacy.getUploadId()).isNull();
        assertThat(legacy.getSourceScope()).isNull();

        IntentExecuteRequest fresh = postedToController(
                "{\"userInput\":\"各产品的销售额占比\",\"contractVersion\":1,\"uploadId\":77,"
                        + "\"sourceScope\":\"current_upload\",\"intentCode\":\"UPLOAD_ANALYSIS\"}");
        assertThat(fresh.getContractVersion()).isEqualTo(1);
        assertThat(fresh.getUploadId()).isEqualTo(77L);
        assertThat(fresh.getSourceScope()).isEqualTo("current_upload");
        // 伪造的 intentCode 只是个普通字段: UploadAnalysisEntryService.applies 看到它就不进新入口 (见服务测试)
        assertThat(fresh.getIntentCode()).isEqualTo("UPLOAD_ANALYSIS");
    }

    @Test
    @DisplayName("SseStreamingService 流入口里确实先调 applies/run, 且发生在翻页分支之前、终态走 streamTerminalResponse")
    void streamingServiceCallsTheEntryBeforeAnyOtherRouting() throws Exception {
        Path source = Path.of("src/main/java/com/cretas/aims/service/execution/SseStreamingService.java");
        String text = Files.readString(source, StandardCharsets.UTF_8);
        int worker = text.indexOf("F006BossQuestionClient.Cancellation miniCancellation) {");
        assertThat(worker).as("找到流 worker").isPositive();
        int applies = text.indexOf("uploadAnalysisEntry.applies(factoryId, request)", worker);
        int run = text.indexOf("uploadAnalysisEntry.run(factoryId, request, userId, userRole)", worker);
        int terminal = text.indexOf("streamTerminalResponse(emitter, uploadOutcome.terminal(), startTime)", worker);
        int pagination = text.indexOf("if (isPaginationRequest(request)) {", worker);
        assertThat(applies).isPositive();
        assertThat(run).isGreaterThan(applies);
        assertThat(terminal).isGreaterThan(run);
        assertThat(pagination).as("入口先于翻页 / 识别 / 工具路由").isGreaterThan(terminal);
    }
}
