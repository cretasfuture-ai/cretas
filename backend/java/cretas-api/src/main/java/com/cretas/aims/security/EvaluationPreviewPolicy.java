package com.cretas.aims.security;

import com.cretas.aims.exception.BusinessException;
import jakarta.servlet.http.HttpServletRequest;
import org.springframework.beans.factory.annotation.Value;

import java.util.Arrays;
import java.util.Set;
import java.util.stream.Collectors;

/** Server-owned, tenant-bound registration for dedicated evaluation accounts. */
public class EvaluationPreviewPolicy {
    public static final String MESSAGE_KEY = "auth.evaluationPreviewOnly";
    private static final String REQUEST_ATTRIBUTE = EvaluationPreviewPolicy.class.getName();
    private final Set<String> accounts;

    public EvaluationPreviewPolicy(@Value("${cretas.ai.evaluation-preview.accounts:}") String configuredAccounts) {
        accounts = Arrays.stream(configuredAccounts.split(","))
                .map(String::trim)
                .filter(account -> !account.isEmpty())
                .collect(Collectors.toUnmodifiableSet());
        if (accounts.stream().anyMatch(account -> !account.matches("[A-Za-z0-9][A-Za-z0-9_.-]*:[1-9][0-9]*")
                || account.startsWith("PLATFORM:"))) {
            throw new IllegalArgumentException("Invalid evaluation preview account registration (expected factoryId:userId)");
        }
    }

    public boolean isRegistered(String factoryId, Long userId) {
        return factoryId != null && userId != null && accounts.contains(factoryId + ":" + userId);
    }

    public static boolean admitPreviewRoute(HttpServletRequest request, String factoryId) {
        String prefix = "/api/mobile/" + factoryId + "/ai-intents/";
        if (!"POST".equals(request.getMethod()) || !Set.of(prefix + "execute", prefix + "execute/stream",
                prefix + "preview").contains(request.getRequestURI())) {
            return false;
        }
        request.setAttribute(REQUEST_ATTRIBUTE, Boolean.TRUE);
        return true;
    }

    public static boolean isPreviewRequest(HttpServletRequest request) {
        return Boolean.TRUE.equals(request.getAttribute(REQUEST_ATTRIBUTE));
    }

    public static Denied denied() {
        return new Denied();
    }

    public static final class Denied extends BusinessException {
        private Denied() {
            super(403, com.cretas.aims.i18n.ErrorMessages.text(MESSAGE_KEY));
        }
    }
}
