package com.cretas.aims.i18n;

import com.cretas.aims.entity.FactorySettings;
import com.cretas.aims.entity.User;
import com.cretas.aims.repository.FactorySettingsRepository;
import com.cretas.aims.repository.UserRepository;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Component;

/**
 * 通知收件语言。定时任务、异步线程没有请求上下文，所以这里<b>从不读</b> {@link RequestLocaleContext}
 * 或 JVM locale：有具体收件人 → 用户个人语言 → 工厂默认 → zh-CN；工厂/角色广播（一条记录只能一种语言）→ 工厂默认。
 * 每次按收件工厂现查，同一线程连续给两个工厂发不会串语言。
 */
@Component
@RequiredArgsConstructor
public class RecipientLocale {
    private final UserRepository users;
    private final FactorySettingsRepository settings;

    public String forFactory(String factoryId) {
        if (factoryId == null) return SupportedLocale.DEFAULT;
        return SupportedLocale.factoryDefault(settings.findByFactoryId(factoryId)
                .map(FactorySettings::getLanguage).orElse(null));
    }

    public String forUser(String factoryId, Long userId) {
        if (userId != null && factoryId != null) {
            String personal = SupportedLocale.canonical(users.findByIdAndFactoryId(userId, factoryId)
                    .map(User::getPreferredLanguage).orElse(null));
            if (personal != null) return personal;
        }
        return forFactory(factoryId);
    }

    public String forUser(String factoryId, User user) {
        String personal = user == null ? null : SupportedLocale.canonical(user.getPreferredLanguage());
        return personal != null ? personal : forFactory(factoryId);
    }
}
