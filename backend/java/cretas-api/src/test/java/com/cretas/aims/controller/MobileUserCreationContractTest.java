package com.cretas.aims.controller;

import com.cretas.aims.config.EnumCoercionJacksonConfig;
import com.cretas.aims.entity.User;
import com.cretas.aims.exception.GlobalExceptionHandler;
import com.cretas.aims.mapper.UserMapper;
import com.cretas.aims.repository.FactoryRepository;
import com.cretas.aims.repository.UserRepository;
import com.cretas.aims.repository.inventory.PurchaseOrderRepository;
import com.cretas.aims.service.MobileService;
import com.cretas.aims.service.impl.UserServiceImpl;
import com.cretas.aims.utils.ExcelUtil;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;
import org.mockito.ArgumentCaptor;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.autoconfigure.jackson.JacksonAutoConfiguration;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.http.MediaType;
import org.springframework.http.converter.json.MappingJackson2HttpMessageConverter;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.ResultActions;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

@SpringBootTest(classes = {JacksonAutoConfiguration.class, EnumCoercionJacksonConfig.class},
        webEnvironment = SpringBootTest.WebEnvironment.NONE)
class MobileUserCreationContractTest {

    @Autowired
    private ObjectMapper objectMapper;

    private UserRepository users;
    private MockMvc mvc;

    @BeforeEach
    void setUp() {
        users = mock(UserRepository.class);
        when(users.save(any(User.class))).thenAnswer(call -> call.getArgument(0));
        var service = new UserServiceImpl(users, mock(FactoryRepository.class), new UserMapper(),
                mock(PasswordEncoder.class), mock(ExcelUtil.class));
        mvc = MockMvcBuilders.standaloneSetup(new UserController(service, mock(MobileService.class),
                        mock(PurchaseOrderRepository.class)))
                .setMessageConverters(new MappingJackson2HttpMessageConverter(objectMapper))
                .setControllerAdvice(new GlobalExceptionHandler())
                .build();
    }

    @ParameterizedTest
    @CsvSource({"factory_user,Factory User,operator,true",
            "platform_user,Platform User,operator,true",
            "hr_user,HR User,operator,false",
            "hr_warehouse,HR User,warehouse_worker,false"})
    void mobileCreateBindsAndSavesIdentity(String username, String name, String role, boolean active)
            throws Exception {
        create("""
                {"username":"%s","password":"Fixture!Pass9","fullName":"%s","roleCode":"%s"%s}
                """.formatted(username, name, role, active ? ",\"isActive\":true" : ""))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.fullName").value(name))
                .andExpect(jsonPath("$.data.roleCode").value(role))
                .andExpect(jsonPath("$.data.isActive").value(active));

        assertSavedIdentity(name, role);
    }

    @Test
    void legacyMobileCreatePreservesNameAndRole() throws Exception {
        create("""
                {"username":"legacy_user","password":"Fixture!Pass9","realName":"旧版员工","role":"operator"}
                """)
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.fullName").value("旧版员工"))
                .andExpect(jsonPath("$.data.roleCode").value("operator"));

        assertSavedIdentity("旧版员工", "operator");
    }

    @ParameterizedTest
    @ValueSource(strings = {"worker", "warehouse_keeper", "PLATFORM_ADMIN"})
    void legacyMobileCreateRejectsUnsupportedRole(String role) throws Exception {
        create("""
                {"username":"legacy_user","password":"Fixture!Pass9","realName":"旧版员工","role":"%s"}
                """.formatted(role))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.success").value(false))
                .andExpect(jsonPath("$.message").value("所选角色不受支持，请更新应用后重新选择角色。"))
                .andExpect(jsonPath("$.trace").doesNotExist());

        verifyNoInteractions(users);
    }

    private ResultActions create(String body) throws Exception {
        return mvc.perform(post("/api/mobile/F006/users").contentType(MediaType.APPLICATION_JSON).content(body));
    }

    private void assertSavedIdentity(String name, String role) {
        ArgumentCaptor<User> saved = ArgumentCaptor.forClass(User.class);
        verify(users).save(saved.capture());
        assertThat(saved.getValue().getFactoryId()).isEqualTo("F006");
        assertThat(saved.getValue().getFullName()).isEqualTo(name);
        assertThat(saved.getValue().getRoleCode()).isEqualTo(role);
    }
}
