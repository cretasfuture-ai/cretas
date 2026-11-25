package com.cretas.aims.ai.tool.impl.sop;

import com.cretas.aims.ai.client.DashScopeClient;
import com.cretas.aims.ai.dto.ChatCompletionResponse;
import com.cretas.aims.ai.dto.ToolCall;
import com.cretas.aims.ai.tool.ToolExecutor;
import com.cretas.aims.ai.tool.ToolRegistry;
import com.cretas.aims.ai.tool.WriteGuardService;
import com.cretas.aims.config.DashScopeConfig;
import com.cretas.aims.config.OssConfig;
import com.cretas.aims.controller.SopController;
import com.cretas.aims.dto.sop.SopUploadResponse;
import com.cretas.aims.entity.User;
import com.cretas.aims.entity.smartbi.AiAgentRule;
import com.cretas.aims.entity.smartbi.SkuComplexity;
import com.cretas.aims.event.SopUploadedEvent;
import com.cretas.aims.exception.BusinessException;
import com.cretas.aims.i18n.RequestLocaleContext;
import com.cretas.aims.repository.UserRepository;
import com.cretas.aims.repository.smartbi.AiAgentRuleRepository;
import com.cretas.aims.repository.smartbi.SkuComplexityRepository;
import com.cretas.aims.security.AuthenticatedActor;
import com.cretas.aims.security.AuthenticatedActorType;
import com.cretas.aims.service.OssService;
import com.cretas.aims.service.PermissionService;
import com.cretas.aims.service.SopAgentOrchestrator;
import com.cretas.aims.service.execution.ToolPermissionChain;
import com.cretas.aims.service.impl.SopAgentOrchestratorImpl;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.datatype.jsr310.JavaTimeModule;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.springframework.boot.test.system.CapturedOutput;
import org.springframework.boot.test.system.OutputCaptureExtension;
import org.springframework.context.ApplicationEventPublisher;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.test.util.ReflectionTestUtils;

import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;
import java.util.Optional;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

@ExtendWith(OutputCaptureExtension.class)
class SopUploadAnalysisTest {
    private static final String FACTORY = "F006";
    private static final String ROLE = "production_manager";
    private static final String STORAGE_URL = "https://media.example/F006/files/sop/upload";
    private static final String QUERY = "Signature=synthetic%2Bproof%3D&Expires=987654";
    private static final String READ_URL = STORAGE_URL + "?" + QUERY;
    private static final String STEPS = """
            {"steps":[{"name":"Wash"},{"name":"Cut"},{"name":"Pack"}],"metadata":{"productName":"Vegetables"}}
            """;
    private static final AuthenticatedActor UPLOADER =
            new AuthenticatedActor(AuthenticatedActorType.FACTORY_USER, 7L, FACTORY, ROLE);

    private final ObjectMapper mapper = new ObjectMapper().registerModule(new JavaTimeModule());
    private final DashScopeClient model = mock(DashScopeClient.class);
    private final OssService oss = mock(OssService.class);
    private final AiAgentRuleRepository rules = mock(AiAgentRuleRepository.class);
    private final SkuComplexityRepository complexities = mock(SkuComplexityRepository.class);
    private final ChatCompletionResponse vision = mock(ChatCompletionResponse.class);
    private final ToolRegistry registry = mock(ToolRegistry.class);
    private final SopParseDocumentTool parser = spy(new SopParseDocumentTool());
    private SopController controller;

    @BeforeEach
    void wireUploadFlow() throws Exception {
        SopAgentOrchestratorImpl orchestrator = new SopAgentOrchestratorImpl();
        PermissionService permissions = mock(PermissionService.class);
        UserRepository users = mock(UserRepository.class);
        ToolPermissionChain chain = mock(ToolPermissionChain.class);
        User user = new User();
        user.setId(UPLOADER.id());
        user.setFactoryId(FACTORY);
        user.setRoleCode(ROLE);
        user.setIsActive(true);
        when(users.findById(UPLOADER.id())).thenReturn(Optional.of(user));
        when(permissions.hasAnyPermission(user, SopAgentOrchestrator.UPLOAD_PERMISSION)).thenReturn(true);
        when(chain.denyReason(any(), eq(FACTORY), eq(ROLE), isNull(), anyMap())).thenReturn(Optional.empty());
        ReflectionTestUtils.setField(orchestrator, "objectMapper", mapper);
        ReflectionTestUtils.setField(orchestrator, "ruleRepository", rules);
        ReflectionTestUtils.setField(orchestrator, "toolRegistry", registry);
        ReflectionTestUtils.setField(orchestrator, "userRepository", users);
        ReflectionTestUtils.setField(orchestrator, "permissionService", permissions);
        ReflectionTestUtils.setField(orchestrator, "toolPermissionChain", chain);
        ReflectionTestUtils.setField(orchestrator, "writeGuardService", new WriteGuardService());

        SopAnalyzeComplexityTool analyzer = new SopAnalyzeComplexityTool();
        SkuUpdateComplexityTool updater = new SkuUpdateComplexityTool();
        for (ToolExecutor tool : List.of(parser, analyzer, updater)) {
            ReflectionTestUtils.setField(tool, "objectMapper", mapper);
            when(registry.getExecutor(tool.getToolName())).thenReturn(Optional.of(tool));
        }
        ReflectionTestUtils.setField(parser, "dashScopeClient", model);
        ReflectionTestUtils.setField(parser, "dashScopeConfig", new DashScopeConfig());
        ReflectionTestUtils.setField(parser, "ossService", oss);
        ReflectionTestUtils.setField(analyzer, "dashScopeClient", model);
        ReflectionTestUtils.setField(updater, "skuComplexityRepository", complexities);
        ReflectionTestUtils.setField(updater, "eventPublisher", mock(ApplicationEventPublisher.class));
        when(complexities.save(any(SkuComplexity.class))).thenAnswer(call -> call.getArgument(0));
        when(model.chatCompletionForVision(eq(FACTORY), any())).thenReturn(vision);
        when(vision.getContent()).thenReturn(STEPS);
        when(model.chat(anyString(), anyString()))
                .thenReturn("{\"level\":2,\"reason\":\"Three steps\",\"stepCount\":3}");

        OssConfig config = mock(OssConfig.class);
        when(config.getAccessKeyId()).thenReturn("test-fixture");
        when(oss.isAvailable()).thenReturn(true);
        when(oss.uploadFile(any(), eq("sop"), eq(FACTORY))).thenReturn(STORAGE_URL);
        when(oss.signBusinessRead(FACTORY, STORAGE_URL, "files/sop", "images/sop")).thenReturn(READ_URL);
        doReturn("").when(parser).extractPdfText(READ_URL);
        // Run the subscriber inline to make both paths observable in the same request.
        controller = new SopController(event -> orchestrator.handleSopUpload((SopUploadedEvent) event),
                config, oss, orchestrator);
    }

    @ParameterizedTest
    @CsvSource({"image/png,sop.png", "application/pdf,sop.pdf"})
    void signedVisionUploadRunsAllThreeStepsAndSavesOnce(String mime, String name) throws Exception {
        SopUploadResponse response = upload(mime, name, true);
        assertThat(response.getAnalysisResult().getSuccess()).isTrue();
        assertThat(parseOutput(response).path("stepCount").asInt()).isEqualTo(3);
        assertThat(parseOutput(response).path("content").asText()).contains("Wash", "Cut", "Pack", "Vegetables");
        verify(model).chatCompletionForVision(eq(FACTORY), any());
        verify(model).chat(anyString(), contains("Pack"));
        verify(complexities).save(argThat(sku -> sku.getFactoryId().equals(FACTORY)
                && sku.getSkuCode().equals("SKU1") && sku.getComplexityLevel() == 2 && sku.getStepCount() == 3));
    }

    @Test
    void echoedReadCredentialsAreRemovedFromOutputNextModelAndLogs(CapturedOutput logs) throws Exception {
        String encodedUrl = URLEncoder.encode(READ_URL, StandardCharsets.UTF_8);
        String encodedQuery = URLEncoder.encode(QUERY, StandardCharsets.UTF_8);
        String decodedQuery = "Signature=synthetic+proof=&Expires=987654";
        String mixedEncoding = "Sign%61ture%3Dsynthe%74ic%2bproof%3d&Exp%69res=98%37654";
        when(vision.getContent()).thenReturn(mapper.writeValueAsString(Map.of(
                "steps", List.of(Map.of("name", "Wash", "description", READ_URL + " " + encodedUrl)),
                "metadata", Map.of("notes", List.of(QUERY, encodedQuery, decodedQuery, "synthetic+proof=", mixedEncoding)))));

        SopUploadResponse response = upload("image/png", "sop.png", true);

        assertThat(response.getAnalysisResult().getSuccess()).isTrue();
        assertThat(parseOutput(response).toString()).contains("Wash")
                .doesNotContain("synthetic", QUERY, encodedUrl, encodedQuery, decodedQuery, mixedEncoding);
        assertThat(mapper.writeValueAsString(response)).contains(STORAGE_URL)
                .doesNotContain("synthetic", "987654", mixedEncoding);
        var prompt = org.mockito.ArgumentCaptor.forClass(String.class);
        verify(model).chat(anyString(), prompt.capture());
        assertThat(prompt.getValue()).contains("Wash").doesNotContain("synthetic", "987654", mixedEncoding);
        assertThat(logs.getAll()).contains("sop_parse_document", "sku_update_complexity")
                .doesNotContain("synthetic", "987654", mixedEncoding);
    }

    @Test
    void signedNonJsonIsAReadableParseFailure(CapturedOutput logs) {
        when(vision.getContent()).thenReturn("Unable to read " + READ_URL);

        SopUploadResponse response = upload("image/png", "sop.png", true);

        assertThat(response.getAnalysisResult().getSuccess()).isFalse();
        assertThat(response.getAnalysisResultMap()).containsEntry("failedStep", "sop_parse_document");
        assertThat(response.getAnalysisResult().getErrorMessage()).contains("识别", "图片");
        assertThat(response.getAnalysisResultMap().toString()).doesNotContain("synthetic");
        assertThat(logs.getAll()).doesNotContain("synthetic");
        verify(model, never()).chat(anyString(), anyString());
        verifyNoInteractions(complexities);
    }

    @Test
    void unsignedVisionKeepsLegacyContent() throws Exception {
        when(oss.signBusinessRead(FACTORY, STORAGE_URL, "files/sop", "images/sop")).thenReturn(STORAGE_URL);
        String original = "OCR prefix " + STEPS;
        when(vision.getContent()).thenReturn(original);

        SopUploadResponse response = upload("image/png", "sop.png", true);

        assertThat(response.getAnalysisResult().getSuccess()).isTrue();
        assertThat(parseOutput(response).path("content").asText()).isEqualTo(original);
    }

    @Test
    void encodedReadLinkIsNotReflectedByManualAnalysisOrDirectTool(CapturedOutput logs) throws Exception {
        String encodedLink = URLEncoder.encode(READ_URL, StandardCharsets.UTF_8);
        var args = Map.of("fileUrl", encodedLink, "fileType", "IMAGE", "skuCode", "SKU1");

        assertThatThrownBy(() -> controller.analyzeSop(FACTORY, args))
                .isInstanceOf(BusinessException.class)
                .hasMessageContaining("链接格式无效")
                .hasMessageNotContaining("synthetic");

        ToolCall call = ToolCall.builder().id("encoded-read-link").function(ToolCall.FunctionCall.builder()
                .name(parser.getToolName()).arguments(mapper.writeValueAsString(args)).build()).build();
        String result = parser.execute(call, Map.of("factoryId", FACTORY, "userId", UPLOADER.id()));

        assertThat(mapper.readTree(result).path("success").asBoolean()).isFalse();
        assertThat(result).contains("链接格式无效").doesNotContain("synthetic", encodedLink);
        assertThat(logs.getAll()).doesNotContain("synthetic", encodedLink);
        verifyNoInteractions(model, complexities);
    }

    @ParameterizedTest
    @CsvSource({"zh-CN,分析 SOP 复杂度,文档内容", "en-US,Analyze SOP complexity,document content",
            "it-IT,Analisi della complessità della SOP,contenuto del documento"})
    void missingParameterFailureNamesStepAndInputInRequestLanguage(String language, String step, String input)
            throws Exception {
        SopParseDocumentTool emptyParser = mock(SopParseDocumentTool.class);
        when(emptyParser.getToolName()).thenReturn("sop_parse_document");
        when(emptyParser.getAccessMode()).thenReturn(ToolExecutor.AccessMode.READ);
        when(emptyParser.execute(any(), anyMap())).thenReturn("{\"success\":true,\"data\":{\"steps\":[]}}");
        when(registry.getExecutor("sop_parse_document")).thenReturn(Optional.of(emptyParser));

        try (var ignored = RequestLocaleContext.bind(language)) {
            SopUploadResponse response = upload("image/png", "sop.png", true);
            assertThat(response.getAnalysisResult().getErrorMessage()).contains(step, input)
                    .doesNotContain("SopAnalyzeComplexityTool");
        }
        verifyNoInteractions(complexities);
    }

    @Test
    void asyncDefaultRunsOnceWhenSynchronousAnalysisIsDisabled() {
        SopUploadResponse response = upload("image/png", "sop.png", false);

        assertThat(response.getAnalysisResult()).isNull();
        verify(model).chatCompletionForVision(eq(FACTORY), any());
        verify(complexities).save(any());
    }

    @Test
    void asyncCustomRuleStillRunsWhenSynchronousAnalysisIsDisabled() throws Exception {
        AiAgentRule custom = new AiAgentRule();
        custom.setToolChainConfig("""
                {"tools":[{"toolName":"sop_parse_document","paramsMapping":{"fileUrl":"#{fileUrl}"}}]}
                """);
        when(rules.findByFactoryIdAndTriggerTypeAndIsActiveTrue(FACTORY, AiAgentRule.TRIGGER_SOP_UPLOAD))
                .thenReturn(List.of(custom));

        assertThat(upload("image/png", "sop.png", false).getAnalysisResult()).isNull();
        verify(model).chatCompletionForVision(eq(FACTORY), any());
        verify(model, never()).chat(anyString(), anyString());
        verifyNoInteractions(complexities);
    }

    @Test
    void uploaderFromAnotherFactoryCannotAnalyzeOrWrite() {
        var otherFactory = new AuthenticatedActor(AuthenticatedActorType.FACTORY_USER, UPLOADER.id(), "F999", ROLE);
        SopUploadResponse response = upload("image/png", "sop.png", true, otherFactory);

        assertThat(response.getAnalysisResult().getSuccess()).isFalse();
        assertThat(response.getAnalysisResult().getErrorMessage()).contains("本厂用户");
        verifyNoInteractions(model, complexities);
    }

    private SopUploadResponse upload(String mime, String name, boolean autoAnalyze) {
        return upload(mime, name, autoAnalyze, UPLOADER);
    }

    private SopUploadResponse upload(String mime, String name, boolean autoAnalyze, AuthenticatedActor actor) {
        var request = new MockHttpServletRequest();
        request.setAttribute(AuthenticatedActor.REQUEST_ATTRIBUTE, actor);
        return controller.uploadSop(FACTORY, new MockMultipartFile("file", name, mime, new byte[]{1}),
                "SKU1", null, autoAnalyze, request).getData();
    }

    private com.fasterxml.jackson.databind.JsonNode parseOutput(SopUploadResponse response) {
        return mapper.valueToTree(response.getAnalysisResultMap()).at("/outputs/parseResult/data");
    }
}
