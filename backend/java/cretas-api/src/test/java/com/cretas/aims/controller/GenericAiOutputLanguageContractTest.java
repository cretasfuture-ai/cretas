package com.cretas.aims.controller;

import com.cretas.aims.ai.client.DashScopeClient;
import com.cretas.aims.ai.dto.ChatCompletionRequest;
import com.cretas.aims.ai.dto.ChatCompletionResponse;
import com.cretas.aims.config.DashScopeConfig;
import com.cretas.aims.dto.ai.GenericChatRequest;
import com.cretas.aims.exception.BusinessException;
import com.cretas.aims.i18n.RequestLocaleContext;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.test.util.ReflectionTestUtils;

import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

class GenericAiOutputLanguageContractTest {
    @Test
    void requestLocaleReachesTheModelAndIncorrectLanguageIsRejectedAtTheEndpoint() {
        var model = mock(DashScopeClient.class);
        var response = mock(ChatCompletionResponse.class);
        var config = mock(DashScopeConfig.class);
        when(config.getFastModel()).thenReturn("test");
        var controller = new GenericAIChatController();
        ReflectionTestUtils.setField(controller, "dashScopeConfig", config);
        ReflectionTestUtils.setField(controller, "dashScopeClient", model);
        var request = GenericChatRequest.builder().messages(List.of(
                GenericChatRequest.Message.builder().role("user").content("查一下报工").build()
        )).build();
        var sent = ArgumentCaptor.forClass(ChatCompletionRequest.class);
        when(model.chatCompletion(sent.capture())).thenReturn(response);

        try (var ignored = RequestLocaleContext.bind("it-IT")) {
            when(response.getContent()).thenReturn("Controlla le registrazioni della produzione.");
            assertThat(controller.chat(request).getData().getContent()).startsWith("Controlla");
            assertThat(sent.getValue().getMessages().getFirst().getContent().toString())
                    .contains("Italian (it-IT)", "fase di produzione");

            when(response.getContent()).thenReturn("请到报工记录查看生产情况。");
            assertThatThrownBy(() -> controller.chat(request)).isInstanceOf(BusinessException.class)
                    .hasMessageContaining("in italiano");
        }
    }
}
