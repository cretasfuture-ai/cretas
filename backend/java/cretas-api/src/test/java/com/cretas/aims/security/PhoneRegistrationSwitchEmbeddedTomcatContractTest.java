package com.cretas.aims.security;

import com.cretas.aims.entity.enums.FactoryUserRole;
import com.cretas.aims.service.TempTokenService;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.core.io.ClassPathResource;
import org.springframework.core.io.support.PropertiesLoaderUtils;

import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

/** No phone-registration property at all: the code default must be closed. */
@SpringBootTest(
        webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT,
        classes = AccountSecurityTomcatSupport.Harness.class,
        properties = {
                "cretas.jwt.secret=embedded-tomcat-test-secret-0123456789-0123456789-0123456789",
                "spring.main.banner-mode=off"
        })
@DisplayName("Phone self-registration is closed unless a deployment opens it")
class PhoneRegistrationSwitchEmbeddedTomcatContractTest extends AccountSecurityTomcatSupport {

    @Autowired private TempTokenService tokens;

    @Test
    void bothPhasesAreClosedAndAnswerEveryPhoneAlike() {
        invitation("F001", "13800138101", FactoryUserRole.factory_super_admin);
        Reply invited = post("/auth/register-phase-one", null, Map.of("phoneNumber", "13800138101"));
        Reply unknown = post("/auth/register-phase-one", null, Map.of("phoneNumber", "13800138199"));
        assertThat(invited.status()).isEqualTo(403);
        assertThat(invited.observable()).isEqualTo(unknown.observable());

        String token = tokens.issue(TempTokenService.Grant.registration("13800138101", "F001"), 30);
        assertThat(post("/auth/register-phase-two", null, Map.of("tempToken", token, "username", "13800138101",
                "password", "New-Pass-456", "realName", "自填姓名", "factoryId", "F001")).status()).isEqualTo(403);
        assertThat(users).isEmpty();
    }

    @Test
    void closingRegistrationDoesNotTouchSignInOrRenewal() {
        account(1L, "F001", "worker", null, "operator");
        Reply session = login("F001", "worker", PASSWORD);
        assertThat(session.status()).isEqualTo(200);
        assertThat(me(session.data().path("token").asText())).isEqualTo(200);
        assertThat(refresh(session.data().path("refreshToken").asText()).status()).isEqualTo(200);
    }

    @Test
    @DisplayName("production states its choice explicitly, under the name the code reads")
    void productionProfileStatesItsChoice() throws Exception {
        assertThat(PropertiesLoaderUtils.loadProperties(new ClassPathResource("application-pg-prod.properties")))
                .containsEntry("cretas.auth.phone-registration-enabled", "${CRETAS_PHONE_REGISTRATION_ENABLED:true}");
    }
}
