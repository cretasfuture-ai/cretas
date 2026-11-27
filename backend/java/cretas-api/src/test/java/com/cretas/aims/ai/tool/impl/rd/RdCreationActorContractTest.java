package com.cretas.aims.ai.tool.impl.rd;

import com.cretas.aims.ai.dto.ToolCall;
import com.cretas.aims.ai.tool.AbstractBusinessTool;
import com.cretas.aims.ai.tool.ToolRbacGuard;
import com.cretas.aims.entity.rd.ProductSample;
import com.cretas.aims.entity.rd.RdRequest;
import com.cretas.aims.repository.rd.ProductSampleRepository;
import com.cretas.aims.repository.rd.RdRequestRepository;
import com.cretas.aims.security.AuthenticatedActor;
import com.cretas.aims.security.AuthenticatedActorType;
import com.cretas.aims.service.rd.ProductSampleService;
import com.cretas.aims.service.rd.impl.ProductSampleServiceImpl;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.Spy;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.test.util.ReflectionTestUtils;

import java.util.List;
import java.util.Map;
import java.util.Optional;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.nullable;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

@ExtendWith(MockitoExtension.class)
class RdCreationActorContractTest {
    private static final String FACTORY = "F001";
    private static final long EMPLOYEE = 41L;

    @Mock private ProductSampleService service;
    @Spy private ObjectMapper objectMapper = new ObjectMapper();
    @InjectMocks private RdRequestCreateTool requests;
    @InjectMocks private SampleCreateTool samples;

    @Test
    void requestUsesTheAuthenticatedEmployee() throws Exception {
        var created = new RdRequest();
        created.setRequestNumber("RD-fixture");
        created.setStatus("OPEN");
        when(service.createRequest(eq(FACTORY), eq("Customer"), eq(null), eq("Test request"), eq(null), nullable(Long.class)))
                .thenReturn(created);

        try (var ignored = AuthenticatedActor.trustedAsyncScope(employee(FACTORY))) {
            assertThat(execute(requests, Map.of("factoryId", FACTORY, "userId", EMPLOYEE))).contains("RD-fixture");
        }
        verify(service).createRequest(FACTORY, "Customer", null, "Test request", null, EMPLOYEE);
    }

    @Test
    void sampleUsesTheTrustedExecutionContext() throws Exception {
        var created = new ProductSample();
        created.setSampleCode("SAMPLE-fixture");
        created.setName("Trial sample");
        when(service.createSample(eq(FACTORY), eq(null), eq("Trial sample"), eq(null), eq(null), eq(null), nullable(Long.class)))
                .thenReturn(created);

        assertThat(execute(samples, context(employee(FACTORY)))).contains("SAMPLE-fixture");
        verify(service).createSample(FACTORY, null, "Trial sample", null, null, null, EMPLOYEE);
    }

    @Test
    void writesRequireAnAuthenticatedEmployeeOfTheSameFactory() throws Exception {
        var platform = new AuthenticatedActor(AuthenticatedActorType.PLATFORM_ADMIN, EMPLOYEE, FACTORY, "super_admin");
        for (var tool : List.of(requests, samples)) {
            assertThat(execute(tool, Map.of("factoryId", FACTORY, "userId", EMPLOYEE))).contains("\"errorCode\":403");
            assertThat(execute(tool, context(employee("F002")))).contains("\"errorCode\":403");
            assertThat(execute(tool, context(platform))).contains("\"errorCode\":403");
        }
        verifyNoInteractions(service);
    }

    @Test
    void linkedRequestMustBelongToTheEmployeesFactoryBeforeEitherWrite() throws Exception {
        var requestRepository = mock(RdRequestRepository.class);
        var sampleRepository = mock(ProductSampleRepository.class);
        var tool = new SampleCreateTool();
        ReflectionTestUtils.setField(tool, "objectMapper", objectMapper);
        ReflectionTestUtils.setField(tool, "sampleService",
                new ProductSampleServiceImpl(requestRepository, sampleRepository, null, null, null, null));
        var linked = new RdRequest();
        linked.setId("request-fixture");
        linked.setFactoryId("F002");
        linked.setStatus("SUBMITTED");
        when(requestRepository.findById("request-fixture")).thenReturn(Optional.of(linked));
        when(sampleRepository.save(any(ProductSample.class))).thenAnswer(invocation -> invocation.getArgument(0));
        String arguments = """
                {"name":"Trial sample","rdRequestId":"request-fixture"}
                """;
        var employeeContext = context(employee(FACTORY));

        assertThat(execute(tool, employeeContext, arguments)).contains("\"errorCode\":404");
        verify(requestRepository, never()).save(any());
        verifyNoInteractions(sampleRepository);
        assertThat(linked.getStatus()).isEqualTo("SUBMITTED");

        linked.setFactoryId(FACTORY);
        assertThat(execute(tool, employeeContext, arguments)).contains("Trial sample");
        verify(requestRepository).save(linked);
        assertThat(linked.getStatus()).isEqualTo("IN_PROGRESS");
        var saved = org.mockito.ArgumentCaptor.forClass(ProductSample.class);
        verify(sampleRepository).save(saved.capture());
        assertThat(saved.getValue().getFactoryId()).isEqualTo(FACTORY);
        assertThat(saved.getValue().getAssignedTo()).isEqualTo(EMPLOYEE);
        assertThat(saved.getValue().getRdRequestId()).isEqualTo(linked.getId());
    }

    private static AuthenticatedActor employee(String factory) {
        return new AuthenticatedActor(AuthenticatedActorType.FACTORY_USER, EMPLOYEE, factory, "operator");
    }

    private static Map<String, Object> context(AuthenticatedActor actor) {
        return Map.of("factoryId", FACTORY, "userId", EMPLOYEE, ToolRbacGuard.SUBJECT_KEY, actor);
    }

    private static String execute(AbstractBusinessTool tool, Map<String, Object> context) throws Exception {
        return execute(tool, context, """
                {"customerName":"Customer","requirements":"Test request","name":"Trial sample","userId":999}
                """);
    }

    private static String execute(AbstractBusinessTool tool, Map<String, Object> context, String arguments) throws Exception {
        var call = ToolCall.builder().id("rd-fixture")
                .function(ToolCall.FunctionCall.builder().name(tool.getToolName()).arguments(arguments).build())
                .build();
        return tool.execute(call, context);
    }
}
