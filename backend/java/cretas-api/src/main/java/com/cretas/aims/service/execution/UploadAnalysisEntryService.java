package com.cretas.aims.service.execution;

import com.cretas.aims.client.PythonSmartBIClient;
import com.cretas.aims.dto.ai.IntentExecuteRequest;
import com.cretas.aims.dto.ai.IntentExecuteResponse;
import com.cretas.aims.dto.intent.IntentMatchResult;
import com.cretas.aims.entity.smartbi.enums.UploadStatus;
import com.cretas.aims.entity.smartbi.postgres.SmartBiPgExcelUpload;
import com.cretas.aims.repository.smartbi.postgres.SmartBiPgExcelUploadRepository;
import com.cretas.aims.service.canvas.ThresholdKeys;
import com.cretas.aims.service.canvas.ThresholdResolverService;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;

import java.io.IOException;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 「问数据」单一入口第一片 (B355-S1A): 已选上传表是正常识别那一次请求里的一个能力候选 ({@value #CODE})。
 *
 * <p>结构 (organizer 第 1 轮返修后): 本类不再单独调决策。流程由 SseStreamingService 在<b>正常识别处</b>驱动:
 * <ol>
 *   <li>{@link #applies}: 新契约 + uploadId + 非 system + 无客户端 intentCode + 本厂开关;</li>
 *   <li>{@link #verify}: 归属 (按路径工厂) + 状态, 失败 = 同一句拒绝、零模型请求;</li>
 *   <li>通过后 id 放进 {@link UploadRecognitionScope}, 由 AIIntentServiceImpl 并进那一次识别请求的 uploadSource
 *       (同一口径的出站脱敏、同一熔断/计量, 带上传源的请求不碰按原话缓存);</li>
 *   <li>识别结果 {@link #choseUpload} 才调 {@link #stream}: 执行前再验一次归属, 逐块转发上传流事件, 恰好一个终态;
 *       选系统能力 / 先问 / 没答出来由原流程用这一次结果继续, 本类不再识别第二遍。</li>
 * </ol>
 * 客户端传的 intentCode 一律不算决策; 本类没有任何写执行依赖。金额遮蔽由 Python 上传流按转发的可信身份执行。
 */
@Slf4j
@Service
public class UploadAnalysisEntryService {

    public static final String CODE = "UPLOAD_ANALYSIS";
    public static final int CONTRACT_VERSION = 1;
    static final String FAILURE_MESSAGE = "表格分析中断了，没有得到完整结果，请重新提问。";
    private static final ObjectMapper JSON = new ObjectMapper();

    private final ThresholdResolverService thresholds;
    /** smartbi.postgres.enabled=false 的部署里没有这个库: 取不到就按「找不到表」拒绝, 不让整个应用起不来。 */
    private final ObjectProvider<SmartBiPgExcelUploadRepository> uploads;
    private final PythonSmartBIClient smartBi;

    @Autowired
    public UploadAnalysisEntryService(ThresholdResolverService thresholds,
                                      ObjectProvider<SmartBiPgExcelUploadRepository> uploads,
                                      PythonSmartBIClient smartBi) {
        this.thresholds = thresholds;
        this.uploads = uploads;
        this.smartBi = smartBi;
    }

    /** 上传流事件转给客户端的出口 (SseStreamingService 里是 sendSseEvent(emitter, ...))。 */
    @FunctionalInterface
    public interface Sink {
        void emit(String event, Object data) throws IOException;
    }

    /** 验证结果: 要么是已验证的 uploadId, 要么是一个拒绝终态。 */
    public record Verification(Long uploadId, IntentExecuteResponse denial) {
        public boolean ok() {
            return denial == null;
        }
    }

    public boolean applies(String factoryId, IntentExecuteRequest request) {
        if (request == null || factoryId == null) return false;
        Integer version = request.getContractVersion();
        if (version == null || version < CONTRACT_VERSION || request.getUploadId() == null) return false;
        if ("system".equalsIgnoreCase(request.getSourceScope())) return false;
        if (request.getIntentCode() != null && !request.getIntentCode().isBlank()) return false;
        if (request.getUserInput() == null || request.getUserInput().isBlank()) return false;
        return enabledFor(factoryId);
    }

    boolean enabledFor(String factoryId) {
        try {
            return "true".equalsIgnoreCase(
                    thresholds.getString(factoryId, ThresholdKeys.AI_UPLOAD_ENTRY_ENABLED, "false").trim());
        } catch (RuntimeException e) {
            log.warn("上传入口开关读取失败, 按关闭处理: factoryId={} err={}", factoryId, e.getClass().getSimpleName());
            return false;
        }
    }

    /** 发任何模型请求之前: 归属 + 状态。他人 / 他厂 / 不存在 / 没处理完, 对外同一句话。 */
    public Verification verify(String factoryId, Long uploadId) {
        SmartBiPgExcelUpload source = ownedUsable(factoryId, uploadId);
        return source == null ? new Verification(null, denied()) : new Verification(source.getId(), null);
    }

    /** 这次识别结果是不是「选了上传表且不需要先问」。 */
    public static boolean choseUpload(IntentMatchResult result) {
        return result != null
                && result.getBestMatch() != null
                && CODE.equals(result.getBestMatch().getIntentCode())
                && !Boolean.TRUE.equals(result.getRequiresConfirmation());
    }

    /**
     * 执行上传流: 先再验一次归属, 然后边收边转, 返回恰好一个终态 (成功或失败)。
     * 失败 / 断流 / 上游 error / done.success=false 都是一个失败终态, 不重试、不补发别的分析请求。
     */
    public IntentExecuteResponse stream(String factoryId, IntentExecuteRequest request, Long userId,
                                        String userRole, Long uploadId, Sink sink) {
        SmartBiPgExcelUpload source = ownedUsable(factoryId, uploadId);
        if (source == null || userId == null) {
            return denied();
        }
        JsonNode[] done = new JsonNode[1];
        try {
            PythonSmartBIClient.GeneralAnalysisCall call = new PythonSmartBIClient.GeneralAnalysisCall(
                    request.getUserInput(), null, null, null, request.getSessionId(),
                    Boolean.FALSE, null, Boolean.FALSE, historyContext(request),
                    String.valueOf(source.getId()), Boolean.TRUE);
            smartBi.streamGeneralAnalysis(factoryId, String.valueOf(userId), userRole, call, event -> {
                JsonNode data = event.data();
                switch (event.event()) {
                    case "status" -> sink.emit("progress", Map.of("stage", "upload_analysis",
                            "message", data != null && data.isTextual() ? data.asText() : ""));
                    case "chunk", "data_source", "charts" -> sink.emit(event.event(), data);
                    case "done" -> done[0] = data;
                    default -> { /* ai_turn 等内部事件不转给客户端 */ }
                }
            });
        } catch (IOException | RuntimeException e) {
            log.warn("上传分析流失败: factoryId={} uploadId={} err={}", factoryId, uploadId, e.getClass().getSimpleName());
            return failure("UPLOAD_STREAM_FAILED", FAILURE_MESSAGE);
        }
        if (done[0] == null || !done[0].path("answer").isTextual() || done[0].path("answer").asText().isBlank()
                || (done[0].has("success") && !done[0].path("success").asBoolean(false))) {
            return failure("UPLOAD_STREAM_FAILED", FAILURE_MESSAGE);
        }
        String answer = done[0].path("answer").asText();
        Map<String, Object> payload = JSON.convertValue(done[0], new TypeReference<LinkedHashMap<String, Object>>() { });
        Map<String, Object> metadata = new LinkedHashMap<>();
        metadata.put("source", "upload");
        metadata.put("uploadId", source.getId());
        return IntentExecuteResponse.builder()
                .intentRecognized(true)
                .intentCode(CODE)
                .status("COMPLETED")
                .message(answer)
                .formattedText(answer)
                .resultData(payload)
                .metadata(metadata)
                .sessionId(request.getSessionId())
                .executedAt(LocalDateTime.now())
                .build();
    }

    /** 同一张表的追问带服务端已有的对话历史 (与识别同一来源); 换表后旧表的历史不在这里 (按会话+表隔离由调用方保证)。 */
    private static Map<String, Object> historyContext(IntentExecuteRequest request) {
        List<Map<String, String>> turns = RecognitionHistoryResolver.effective(request);
        if (turns == null || turns.isEmpty()) return null;
        List<Map<String, String>> history = new ArrayList<>();
        for (Map<String, String> turn : turns) {
            if (turn != null && turn.get("content") != null) {
                history.add(Map.of("role", String.valueOf(turn.getOrDefault("role", "user")),
                        "content", turn.get("content")));
            }
        }
        return history.isEmpty() ? null : Map.of("history", history);
    }

    private SmartBiPgExcelUpload ownedUsable(String factoryId, Long uploadId) {
        try {
            SmartBiPgExcelUploadRepository repository = uploads.getIfAvailable();
            if (repository == null || uploadId == null || factoryId == null) {
                return null;
            }
            return repository.findById(uploadId)
                    .filter(u -> factoryId.equals(u.getFactoryId()))
                    .filter(u -> u.getUploadStatus() == UploadStatus.COMPLETED)
                    .orElse(null);
        } catch (RuntimeException e) {
            log.warn("上传归属校验失败, 按拒绝处理: factoryId={}", factoryId);
            return null;
        }
    }

    /** 他人 / 他厂 / 不存在 / 不可用 对外同一句话, 不泄露某个 id 是否存在。 */
    private static IntentExecuteResponse denied() {
        return failure("UPLOAD_SOURCE_DENIED", "找不到这张表，或当前账号无权使用它。请重新选择表格。");
    }

    private static IntentExecuteResponse failure(String code, String message) {
        Map<String, Object> metadata = new LinkedHashMap<>();
        metadata.put("reasonCode", code);
        return IntentExecuteResponse.builder()
                .intentRecognized(false)
                .status("FAILED")
                .message(message)
                .formattedText(message)
                .metadata(metadata)
                .executedAt(LocalDateTime.now())
                .build();
    }
}
