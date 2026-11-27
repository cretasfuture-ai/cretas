package com.cretas.aims.security;

import com.cretas.aims.client.PythonAnalysisIdentity;
import com.cretas.aims.repository.UserRepository;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Component;

import java.io.IOException;
import java.util.Optional;

/** Resolves configured price visibility for an authenticated, active factory actor. */
@Component
@RequiredArgsConstructor
public class InsightPriceAccess {
    private final UserRepository users;
    private final PriceVisibility prices;

    /** Platform identity already admitted by the dashboard endpoint's factory permission checks. */
    public static Optional<AuthenticatedActor> platformDashboardReader() {
        return AuthenticatedActor.fromCurrentRequest().filter(AuthenticatedActor::hasFactoryBypass);
    }

    public boolean current(String factoryId) {
        return current(factoryId, PriceSensitive.SALES_OR_FINANCE);
    }

    public boolean currentFinance(String factoryId) {
        return current(factoryId, PriceSensitive.FINANCE);
    }

    private boolean current(String factoryId, String permission) {
        try {
            var identity = PythonAnalysisIdentity.forFactory(factoryId);
            return identity.userId() != null
                    && check(factoryId, Long.valueOf(identity.userId()), identity.role(), permission);
        } catch (IOException denied) {
            return false;
        }
    }

    public boolean check(String factoryId, Long userId, String role) {
        return check(factoryId, userId, role, PriceSensitive.SALES_OR_FINANCE);
    }

    private boolean check(String factoryId, Long userId, String role, String permission) {
        try {
            return users.findByIdAndFactoryId(userId, factoryId)
                    .filter(user -> Boolean.TRUE.equals(user.getIsActive()) && role.equalsIgnoreCase(user.getRoleCode()))
                    .map(user -> prices.canView(user, permission))
                    .orElse(false);
        } catch (RuntimeException denied) {
            return false;
        }
    }
}
