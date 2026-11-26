package com.cretas.aims.controller;

import com.cretas.aims.entity.User;
import com.cretas.aims.mapper.UserMapper;
import com.cretas.aims.repository.FactoryRepository;
import com.cretas.aims.repository.UserRepository;
import com.cretas.aims.repository.inventory.PurchaseOrderRepository;
import com.cretas.aims.service.MobileService;
import com.cretas.aims.service.impl.UserServiceImpl;
import com.cretas.aims.utils.ExcelUtil;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.mockito.ArgumentCaptor;
import org.springframework.http.MediaType;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

class MobileUserCreationContractTest {

    @ParameterizedTest
    @CsvSource({"factory_user,Factory User,operator,true",
            "platform_user,Platform User,operator,true",
            "hr_user,HR User,operator,false",
            "hr_warehouse,HR User,warehouse_worker,false"})
    void mobileCreateBindsAndSavesIdentity(String username, String name, String role, boolean active)
            throws Exception {
        UserRepository users = mock(UserRepository.class);
        when(users.save(any(User.class))).thenAnswer(call -> call.getArgument(0));
        var service = new UserServiceImpl(users, mock(FactoryRepository.class), new UserMapper(),
                mock(PasswordEncoder.class), mock(ExcelUtil.class));
        var mvc = MockMvcBuilders.standaloneSetup(new UserController(service, mock(MobileService.class),
                mock(PurchaseOrderRepository.class))).build();

        mvc.perform(post("/api/mobile/F006/users").contentType(MediaType.APPLICATION_JSON).content("""
                {"username":"%s","password":"Fixture!Pass9","fullName":"%s","roleCode":"%s"%s}
                """.formatted(username, name, role, active ? ",\"isActive\":true" : "")))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.fullName").value(name))
                .andExpect(jsonPath("$.data.roleCode").value(role))
                .andExpect(jsonPath("$.data.isActive").value(active));

        ArgumentCaptor<User> saved = ArgumentCaptor.forClass(User.class);
        verify(users).save(saved.capture());
        assertThat(saved.getValue().getFactoryId()).isEqualTo("F006");
        assertThat(saved.getValue().getFullName()).isEqualTo(name);
        assertThat(saved.getValue().getRoleCode()).isEqualTo(role);
    }
}
