package com.cretas.aims.controller;

import com.cretas.aims.annotation.RequirePermission;
import com.cretas.aims.exception.BusinessException;
import com.cretas.aims.security.AuthenticatedActor;
import com.cretas.aims.security.AuthenticatedActorType;
import com.cretas.aims.service.importrecon.ImportReconProfileService;
import com.cretas.aims.service.importrecon.ImportReconService;
import org.junit.jupiter.api.Test;
import org.springframework.mock.web.MockHttpServletRequest;

import java.lang.reflect.Method;
import java.util.Arrays;
import java.util.List;
import java.util.Set;
import java.util.TreeSet;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;

/**
 * 导入对账接口的权限与工厂边界 (B468 S1, 验收 5 / 9)。
 * 权限: 读 = 生产/质检/财务读, 写 (手动跑) = 生产/质检写, 绝不含销售/仓库/采购; 改来源配置 = 工厂配置写;
 * 工厂: 别厂账号 403 且服务层零调用。
 */
class ImportReconControllerContractTest {

    private static final Set<String> READ = new TreeSet<>(List.of("production:read", "production:read_write",
            "quality:read", "quality:read_write", "finance:read", "finance:read_write"));
    private static final Set<String> WRITE = new TreeSet<>(List.of("production:read_write", "quality:read_write"));

    private final ImportReconService service = mock(ImportReconService.class);
    private final ImportReconProfileService profiles = mock(ImportReconProfileService.class);
    private final ImportReconController controller = new ImportReconController(service, profiles);
    private final ImportReconProfileService.SaveRequest save =
            new ImportReconProfileService.SaveRequest(1L, "OUTPUT_BY_DAY", null, true, true);

    private static Set<String> permsOf(String method) {
        for (Method m : ImportReconController.class.getDeclaredMethods()) {
            if (m.getName().equals(method)) {
                RequirePermission rp = m.getAnnotation(RequirePermission.class);
                assertThat(rp).as("%s 必须有 @RequirePermission", method).isNotNull();
                return new TreeSet<>(Arrays.asList(rp.value()));
            }
        }
        throw new AssertionError("没有方法 " + method);
    }

    @Test
    void everyEndpointCarriesExactlyTheExpectedPermissions() {
        for (String m : List.of("listRuns", "listDiffs", "getDiff", "summary", "listProfiles")) {
            assertThat(permsOf(m)).as(m).isEqualTo(READ);
        }
        assertThat(permsOf("saveProfile")).as("与工厂设置同一写权限").containsExactly("system:read_write");
        assertThat(permsOf("triggerRun")).isEqualTo(WRITE);
        for (String m : List.of("listRuns", "listDiffs", "getDiff", "summary", "triggerRun")) {
            assertThat(permsOf(m)).noneMatch(p -> p.startsWith("sales") || p.startsWith("warehouse")
                    || p.startsWith("procurement") || p.startsWith("purchase"));
        }
    }

    private static MockHttpServletRequest loggedInTo(String factoryId) {
        MockHttpServletRequest r = new MockHttpServletRequest();
        r.setAttribute(AuthenticatedActor.REQUEST_ATTRIBUTE,
                new AuthenticatedActor(AuthenticatedActorType.FACTORY_USER, 71L, factoryId, "factory_super_admin"));
        return r;
    }

    @Test
    void anAccountFromAnotherFactoryIsForbiddenAndTheServiceIsNeverCalled() {
        MockHttpServletRequest other = loggedInTo("F-OTHER");
        assertForbidden(() -> controller.listRuns("F1", other));
        assertForbidden(() -> controller.listDiffs("F1", null, null, null, null, other));
        assertForbidden(() -> controller.getDiff("F1", "d1", other));
        assertForbidden(() -> controller.summary("F1", null, null, null, other));
        assertForbidden(() -> controller.triggerRun("F1", null, other));
        assertForbidden(() -> controller.listProfiles("F1", other));
        assertForbidden(() -> controller.saveProfile("F1", save, other));
        verifyNoInteractions(service, profiles);
    }

    @Test
    void positiveControl_theSameAccountOnItsOwnFactoryReachesTheService() {
        var res = controller.listDiffs("F1", null, null, null, null, loggedInTo("F1"));
        assertThat(res.getSuccess()).isTrue();
        verify(service).listDiffs("F1", null, null, null, null);
        controller.triggerRun("F1", null, loggedInTo("F1"));
        verify(service).triggerManual("F1", null, null);
        controller.listProfiles("F1", loggedInTo("F1"));
        verify(profiles).list("F1");
        controller.saveProfile("F1", save, loggedInTo("F1"));
        verify(profiles).save("F1", save);
    }

    private static void assertForbidden(Runnable call) {
        assertThatThrownBy(call::run).isInstanceOf(BusinessException.class)
                .satisfies(e -> assertThat(((BusinessException) e).getCode()).isEqualTo(403));
    }
}
