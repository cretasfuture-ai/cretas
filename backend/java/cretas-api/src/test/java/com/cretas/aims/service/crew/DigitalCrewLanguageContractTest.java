package com.cretas.aims.service.crew;

import com.cretas.aims.ai.capability.*;
import com.cretas.aims.dto.ai.IntentExecuteResponse;
import com.cretas.aims.i18n.RequestLocaleContext;
import com.cretas.aims.i18n.FactoryLocaleResolver;
import com.cretas.aims.i18n.RequestLocaleInterceptor;
import com.cretas.aims.entity.User;
import com.cretas.aims.repository.FactorySettingsRepository;
import com.cretas.aims.security.AuthenticatedActor;
import com.cretas.aims.repository.UserRepository;
import com.cretas.aims.repository.crew.*;
import com.cretas.aims.security.AuthenticatedActorType;
import com.cretas.aims.service.*;
import org.junit.jupiter.api.Test;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;

import java.util.Optional;
import java.util.concurrent.*;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class DigitalCrewLanguageContractTest {
    @Test void unsupportedRequestFallsBackToPersonalPreferenceAtRequestEntry() throws Exception {
        UserRepository users = mock(UserRepository.class);
        User user = mock(User.class);
        when(user.getPreferredLanguage()).thenReturn("en-US");
        when(users.findByIdAndFactoryId(1L, "F1")).thenReturn(Optional.of(user));
        var interceptor = new RequestLocaleInterceptor(new FactoryLocaleResolver(users, mock(FactorySettingsRepository.class)));
        var request = new MockHttpServletRequest();
        request.addHeader("Accept-Language", "fr-FR");
        request.setAttribute(AuthenticatedActor.REQUEST_ATTRIBUTE,
                new AuthenticatedActor(AuthenticatedActorType.FACTORY_USER, 1L, "F1", "operator"));
        var response = new MockHttpServletResponse();
        interceptor.preHandle(request, response, new Object());
        try {
            IntentExecutorService intents = mock(IntentExecutorService.class);
            when(intents.execute(anyString(), any(), anyLong(), anyString())).thenReturn(
                    IntentExecuteResponse.builder().status("READ_MODE_WRITE_BLOCKED").build());
            DigitalCrewService service = new DigitalCrewService(mock(DigitalCrewWorkItemRepository.class),
                    mock(DigitalCrewMemberSettingRepository.class), mock(DigitalCrewRoleMappingRepository.class),
                    mock(DigitalCrewSettingLogRepository.class), mock(DigitalCrewDelegationLockRepository.class),
                    users, mock(PermissionService.class), intents, mock(AIIntentService.class),
                    mock(PreviewTokenService.class), mock(FactoryCapabilityPackSelector.class),
                    mock(FactoryBusinessTypeResolver.class), mock(DigitalCrewExecutionGate.class), mock(PlatformTransactionManager.class));
            assertThat(service.ask("F1", new DigitalCrewService.Actor(AuthenticatedActorType.FACTORY_USER, 1L, "operator"),
                    "planner", "test", null).text()).contains("cannot be delegated");
            assertThat(response.getHeader("Content-Language")).isEqualTo("en-US");
        } finally {
            interceptor.afterCompletion(request, response, new Object(), null);
        }
    }

    @Test void askRefusalUsesRequestLanguageWithoutCrossTalk() throws Exception {
        IntentExecutorService intents = mock(IntentExecutorService.class);
        when(intents.execute(anyString(), any(), anyLong(), anyString())).thenReturn(
                IntentExecuteResponse.builder().status("READ_MODE_WRITE_BLOCKED").build());
        DigitalCrewService service = new DigitalCrewService(mock(DigitalCrewWorkItemRepository.class),
                mock(DigitalCrewMemberSettingRepository.class), mock(DigitalCrewRoleMappingRepository.class),
                mock(DigitalCrewSettingLogRepository.class), mock(DigitalCrewDelegationLockRepository.class),
                mock(UserRepository.class), mock(PermissionService.class), intents, mock(AIIntentService.class),
                mock(PreviewTokenService.class), mock(FactoryCapabilityPackSelector.class),
                mock(FactoryBusinessTypeResolver.class), mock(DigitalCrewExecutionGate.class), mock(PlatformTransactionManager.class));
        var actor = new DigitalCrewService.Actor(AuthenticatedActorType.FACTORY_USER, 1L, "operator");
        java.util.function.Function<String, String> ask = language -> {
            try (var ignored = RequestLocaleContext.bind(language)) {
                return service.ask("F1", actor, "planner", "test", null).text();
            }
        };
        assertThat(ask.apply("zh-CN")).isEqualTo("这件事是写操作，但系统里没有登记谁有权确认，所以不交办。没有执行任何写操作。");
        ExecutorService pool = Executors.newFixedThreadPool(2);
        try {
            Future<String> en = pool.submit(() -> ask.apply("en-US"));
            Future<String> it = pool.submit(() -> ask.apply("it-IT"));
            assertThat(en.get()).contains("cannot be delegated");
            assertThat(it.get()).contains("non può essere delegata");
        } finally { pool.shutdownNow(); }
    }
}
