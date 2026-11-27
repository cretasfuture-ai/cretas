package com.cretas.aims.security;

import com.cretas.aims.entity.enums.FactoryUserRole;
import com.cretas.aims.exception.BusinessException;
import com.cretas.aims.i18n.ErrorMessages;
import com.cretas.aims.repository.UserRepository;

/** Factory and role ceiling for creating factory accounts from an authenticated HTTP request. */
public final class UserCreationScope {
    private final String factoryId;
    private final FactoryUserRole callerRole;

    private UserCreationScope(String factoryId, FactoryUserRole callerRole) {
        this.factoryId = factoryId;
        this.callerRole = callerRole;
    }

    public static UserCreationScope fromRequest(String requestedFactory, UserRepository users) {
        var actor = AuthenticatedActor.fromCurrentRequest().orElseThrow(UserCreationScope::factoryDenied);
        if (actor.hasFactoryBypass()) {
            return new UserCreationScope(requestedFactory, FactoryUserRole.platform_admin);
        }
        if (actor.type() != AuthenticatedActorType.FACTORY_USER || !requestedFactory.equals(actor.factoryId())) {
            throw factoryDenied();
        }
        var user = users.findById(actor.id()).orElseThrow(UserCreationScope::factoryDenied);
        if (!actor.factoryId().equals(user.getFactoryId()) || !Boolean.TRUE.equals(user.getIsActive())) {
            throw factoryDenied();
        }
        var role = user.getRoleEnum();
        if (!role.isActive() || role == FactoryUserRole.platform_admin) {
            throw factoryDenied();
        }
        return new UserCreationScope(actor.factoryId(), role);
    }

    public String factoryId() {
        return factoryId;
    }

    public void requireAssignable(FactoryUserRole target) {
        if (target == null || target == FactoryUserRole.platform_admin
                || (target != callerRole && !callerRole.canManage(target))) {
            throw roleDenied();
        }
    }

    public static BusinessException roleDenied() {
        return new BusinessException(403, ErrorMessages.text("userCreation.roleDenied"))
                .withCode("USER_CREATION_ROLE_DENIED")
                .withHint(ErrorMessages.text("userCreation.roleDeniedHint"))
                .withHintTarget("roleCode");
    }

    private static BusinessException factoryDenied() {
        return new BusinessException(403, ErrorMessages.text("userCreation.factoryDenied"))
                .withCode("USER_CREATION_FACTORY_DENIED");
    }
}
