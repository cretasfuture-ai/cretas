package com.cretas.aims.i18n;

import com.cretas.aims.entity.FactorySettings;
import com.cretas.aims.entity.User;
import com.cretas.aims.repository.FactorySettingsRepository;
import com.cretas.aims.repository.UserRepository;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Component;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.support.TransactionTemplate;

import java.util.function.Supplier;

/**
 * 通知收件语言。定时任务、异步线程没有请求上下文，所以这里<b>从不读</b> {@link RequestLocaleContext}
 * 或 JVM locale：有具体收件人 → 用户个人语言 → 工厂默认 → zh-CN；工厂/角色广播（一条记录只能一种语言）→ 工厂默认。
 * 每次按收件工厂现查，同一线程连续给两个工厂发不会串语言。
 */
@Component
@Slf4j
public class RecipientLocale {
    private final UserRepository users;
    private final FactorySettingsRepository settings;
    private final TransactionTemplate languageRead;

    public RecipientLocale(UserRepository users, FactorySettingsRepository settings,
                           PlatformTransactionManager transactionManager) {
        this.users = users;
        this.settings = settings;
        this.languageRead = new TransactionTemplate(transactionManager);
        this.languageRead.setPropagationBehavior(TransactionDefinition.PROPAGATION_REQUIRES_NEW);
        this.languageRead.setReadOnly(true);
    }

    public String forFactory(String factoryId) {
        if (factoryId == null) return SupportedLocale.DEFAULT;
        String language = readLanguage(factoryId, null, () -> settings.findByFactoryId(factoryId)
                .map(FactorySettings::getLanguage).orElse(null));
        return SupportedLocale.factoryDefault(language);
    }

    public String forUser(String factoryId, Long userId) {
        if (userId != null && factoryId != null) {
            String personal = SupportedLocale.canonical(readLanguage(factoryId, userId,
                    () -> users.findByIdAndFactoryId(userId, factoryId)
                            .map(User::getPreferredLanguage).orElse(null)));
            if (personal != null) return personal;
        }
        return forFactory(factoryId);
    }

    public String forUser(String factoryId, User user) {
        if (factoryId != null && user != null && factoryId.equals(user.getFactoryId())) {
            String personal = SupportedLocale.canonical(user.getPreferredLanguage());
            if (personal != null) return personal;
        }
        return forFactory(factoryId);
    }

    private String readLanguage(String factoryId, Long userId, Supplier<String> query) {
        try {
            return languageRead.execute(status -> query.get());
        } catch (RuntimeException e) {
            // Catch after the isolated transaction has rolled back and the caller's transaction has resumed.
            log.warn("通知语言读取失败: factoryId={}, userId={}", factoryId, userId, e);
            return null;
        }
    }
}
