package com.cretas.aims.service.execution;

import com.cretas.aims.client.PythonAiMatcherClient;
import com.cretas.aims.client.PythonSmartBIClient;
import com.cretas.aims.dto.ai.IntentExecuteRequest;
import com.cretas.aims.dto.ai.IntentExecuteResponse;
import com.cretas.aims.dto.intent.IntentMatchResult;
import com.cretas.aims.dto.intent.PythonIntentMatchRequest;
import com.cretas.aims.entity.smartbi.enums.UploadStatus;
import com.cretas.aims.entity.smartbi.postgres.SmartBiPgExcelUpload;
import com.cretas.aims.repository.smartbi.postgres.SmartBiPgExcelUploadRepository;
import com.cretas.aims.service.canvas.ThresholdKeys;
import com.cretas.aims.service.canvas.ThresholdResolverService;
import com.cretas.aims.service.consent.LlmEgressGuard;
import com.cretas.aims.service.consent.LlmEgressRedactor;
import com.cretas.aims.service.intent.IntentConfigManagementService;
import com.fasterxml.jackson.databind.JsonNode;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;

import java.io.IOException;
import java.time.Duration;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 「问数据」单一入口第一片 (B355-S1A): 流入口 /execute/stream 把用户已选的上传表作为一个能力候选
 * ({@value #CODE}) 交给 Python 决策模型, 由模型选; 选中后经现有 general-analysis 上传流执行, 不再识别第二遍。
 *
 * <p>边界 (红线, 全部在服务端):
 * <ul>
 *   <li>只有新契约 (contractVersion &gt;= 1) + 带 uploadId + 本厂开关 {@link ThresholdKeys#AI_UPLOAD_ENTRY_ENABLED}
 *       为 true 才进来; 否则 {@link #applies} 为 false, 旧客户端 / 开关关时行为逐字不变。</li>
 *   <li>客户端传的 intentCode 一律不算决策: 带了 intentCode 的请求不进这里 (走原显式意图路径), 更不会因此跳过决策。</li>
 *   <li>uploadId 归属 (按路径工厂)、状态、逾期都在发任何模型请求之前验, 他人 / 他厂 / 不存在对外一律同一句话。</li>
 *   <li>原话与历史先脱敏, 脱敏不了不发模型。决策请求里只有 uploadId, 没有表头 / 取值 / 文件名。</li>
 *   <li>本类没有任何写执行依赖: 决策选了系统能力 / 先问 / 没答出来 ⇒ {@link Outcome#passThrough()}, 由原流程按原规则处理。</li>
 *   <li>上传流失败 ⇒ 一个失败终态, 不重试、不补发别的分析请求 (断流不静默二次提问)。金额遮蔽由 Python 上传流按转发的
 *       可信身份执行 (无价格权限只看非金额数据), 这里不另造一份。</li>
 * </ul>
 */
@Slf4j
@Service
public class UploadAnalysisEntryService {

    public static final String CODE = "UPLOAD_ANALYSIS";
    public static final int CONTRACT_VERSION = 1;
    static final String EGRESS_SITE = "upload-entry-decision";
    static final String UNAVAILABLE_MESSAGE = "这张表暂时无法分析，请确认表格已上传完成后重试。";

    private final ThresholdResolverService thresholds;
    /** smartbi.postgres.enabled=false 的部署里没有这个库: 取不到就按「找不到表」拒绝, 不让整个应用起不来。 */
    private final ObjectProvider<SmartBiPgExcelUploadRepository> uploads;
    private final PythonAiMatcherClient matcher;
    private final PythonSmartBIClient smartBi;
    private final LlmEgressGuard egressGuard;
    private final IntentConfigManagementService configService;

    /** 上传源最长可用小时数; 0 = 不限 (默认)。逾期的源不发模型、不分析。 */
    @Value("${cretas.ai.upload-entry.source-max-age-hours:0}")
    private long sourceMaxAgeHours;

    @Autowired
    public UploadAnalysisEntryService(ThresholdResolverService thresholds,
                                      ObjectProvider<SmartBiPgExcelUploadRepository> uploads,
                                      PythonAiMatcherClient matcher,
                                      PythonSmartBIClient smartBi,
                                      LlmEgressGuard egressGuard,
                                      IntentConfigManagementService configService) {
        this.thresholds = thresholds;
        this.uploads = uploads;
        this.matcher = matcher;
        this.smartBi = smartBi;
        this.egressGuard = egressGuard;
        this.configService = configService;
    }

    /** 测试用: 设逾期阈值 (生产由配置注入)。 */
    void setSourceMaxAgeHours(long hours) {
        this.sourceMaxAgeHours = hours;
    }

    /** 本回合是否走新入口: 契约版本 + uploadId + 来源范围 + 没有客户端 intentCode + 本厂开关。 */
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

    /** 本类对流入口的结论: 要么已经给出终态 (拒绝 / 答案 / 失败), 要么交回原流程。 */
    public record Outcome(IntentExecuteResponse terminal) {
        static Outcome passThrough() {
            return new Outcome(null);
        }

        static Outcome of(IntentExecuteResponse response) {
            return new Outcome(response);
        }

        public boolean isTerminal() {
            return terminal != null;
        }
    }

    public Outcome run(String factoryId, IntentExecuteRequest request, Long userId, String userRole) {
        if (userId == null) {
            return Outcome.of(denied());
        }
        // 1. 归属 / 状态 / 逾期: 发任何模型请求之前
        SmartBiPgExcelUpload source = ownedUpload(factoryId, request.getUploadId());
        if (source == null) {
            return Outcome.of(denied());
        }
        if (source.getUploadStatus() != UploadStatus.COMPLETED) {
            return Outcome.of(failure("UPLOAD_NOT_READY", UNAVAILABLE_MESSAGE));
        }
        if (expired(source)) {
            return Outcome.of(failure("UPLOAD_EXPIRED", "这张表的分析窗口已过期，请重新选择表格。"));
        }

        // 2. 原话与历史先脱敏; 脱敏不了不发模型
        List<Map<String, String>> userTurns = new ArrayList<>();
        for (Map<String, String> turn : RecognitionHistoryResolver.effective(request)) {
            if (turn != null && "user".equalsIgnoreCase(turn.get("role"))) {
                userTurns.add(turn);
            }
        }
        List<String> texts = new ArrayList<>();
        texts.add(request.getUserInput());
        for (Map<String, String> turn : userTurns) {
            texts.add(turn.get("content"));
        }
        LlmEgressRedactor.Result redacted;
        try {
            redacted = egressGuard.texts(EGRESS_SITE, factoryId, Map.of(), texts);
        } catch (RuntimeException e) {
            return Outcome.of(failure("EGRESS_REFUSED", refusalMessage()));
        }
        if (redacted == null || redacted.refused()) {
            return Outcome.of(failure("EGRESS_REFUSED", refusalMessage()));
        }
        List<Map<String, String>> sentTurns = new ArrayList<>();
        for (int i = 0; i < userTurns.size(); i++) {
            Map<String, String> copy = new LinkedHashMap<>(userTurns.get(i));
            copy.put("content", redacted.text(i + 1));
            sentTurns.add(copy);
        }

        // 3. 决策: 由 Python 决策模型在「系统能力 + 已选上传表」里选; 本类不判句子
        IntentMatchResult decision;
        try {
            String businessType = configService.resolveBusinessDomain(factoryId);
            decision = matcher.match(PythonIntentMatchRequest.builder()
                    .query(redacted.text(0))
                    .factoryId(factoryId)
                    .userId(String.valueOf(userId))
                    .role(userRole == null ? "" : userRole)
                    .businessType(businessType == null ? "" : businessType)
                    .history(sentTurns)
                    .mode(request.getMode())
                    .requireDecision(Boolean.TRUE)
                    .uploadSource(PythonIntentMatchRequest.UploadSource.builder()
                            .uploadId(source.getId()).build())
                    .options(PythonIntentMatchRequest.Options.builder()
                            .enableLlmFallback(Boolean.TRUE).timeoutMs(30000).minConfidence(0.7).build())
                    .build());
        } catch (RuntimeException e) {
            log.warn("上传入口决策不可用, 交回原流程: factoryId={} err={}", factoryId, e.getClass().getSimpleName());
            return Outcome.passThrough();
        }
        if (!chose(decision)) {
            // 选了系统能力 / 要先问 / 没答出来: 不抢进上传表, 也不在这里替它做主, 交原流程
            return Outcome.passThrough();
        }

        // 4. 选中上传表: 已验证的决策结果直接带进上传流, 不再识别
        return Outcome.of(analyse(factoryId, request, userId, userRole, source));
    }

    private static boolean chose(IntentMatchResult decision) {
        return decision != null
                && decision.getBestMatch() != null
                && CODE.equals(decision.getBestMatch().getIntentCode())
                && !Boolean.TRUE.equals(decision.getRequiresConfirmation());
    }

    private SmartBiPgExcelUpload ownedUpload(String factoryId, Long uploadId) {
        try {
            SmartBiPgExcelUploadRepository repository = uploads.getIfAvailable();
            if (repository == null) {
                return null;
            }
            return repository.findById(uploadId)
                    .filter(u -> factoryId.equals(u.getFactoryId()))
                    .orElse(null);
        } catch (RuntimeException e) {
            log.warn("上传归属校验失败, 按拒绝处理: factoryId={}", factoryId);
            return null;
        }
    }

    private boolean expired(SmartBiPgExcelUpload source) {
        if (sourceMaxAgeHours <= 0) return false;
        LocalDateTime created = source.getCreatedAt();
        return created == null || Duration.between(created, LocalDateTime.now()).toHours() >= sourceMaxAgeHours;
    }

    private IntentExecuteResponse analyse(String factoryId, IntentExecuteRequest request, Long userId,
                                          String userRole, SmartBiPgExcelUpload source) {
        StringBuilder chunks = new StringBuilder();
        String[] doneAnswer = new String[1];
        try {
            PythonSmartBIClient.GeneralAnalysisCall call = new PythonSmartBIClient.GeneralAnalysisCall(
                    request.getUserInput(), null, null, null, request.getSessionId(),
                    Boolean.FALSE, null, Boolean.FALSE, null,
                    String.valueOf(source.getId()), Boolean.TRUE);
            smartBi.streamGeneralAnalysis(factoryId, String.valueOf(userId), userRole, call, event -> {
                JsonNode data = event.data();
                if ("chunk".equals(event.event()) && data != null && data.isTextual()) {
                    chunks.append(data.asText());
                } else if ("done".equals(event.event()) && data != null && data.path("answer").isTextual()) {
                    doneAnswer[0] = data.path("answer").asText();
                }
            });
        } catch (IOException | RuntimeException e) {
            // 断流 / 上游失败: 一个失败终态, 不重试、不补发别的分析
            log.warn("上传分析流失败: factoryId={} uploadId={} err={}", factoryId, source.getId(),
                    e.getClass().getSimpleName());
            return failure("UPLOAD_STREAM_FAILED", "表格分析中断了，没有得到完整结果，请重新提问。");
        }
        String answer = doneAnswer[0] != null && !doneAnswer[0].isBlank() ? doneAnswer[0] : chunks.toString();
        if (answer.isBlank()) {
            return failure("UPLOAD_STREAM_FAILED", "表格分析中断了，没有得到完整结果，请重新提问。");
        }
        Map<String, Object> metadata = new LinkedHashMap<>();
        metadata.put("source", "upload");
        metadata.put("uploadId", source.getId());
        return IntentExecuteResponse.builder()
                .intentRecognized(true)
                .intentCode(CODE)
                .status("COMPLETED")
                .message(answer)
                .formattedText(answer)
                .metadata(metadata)
                .sessionId(request.getSessionId())
                .executedAt(LocalDateTime.now())
                .build();
    }

    private static String refusalMessage() {
        return "这句话里有无法脱敏的内容，没有发给 AI。请直接点选要分析的表格，或换一种说法。";
    }

    /** 他人 / 他厂 / 不存在 对外同一句话, 不泄露某个 id 是否存在。 */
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
