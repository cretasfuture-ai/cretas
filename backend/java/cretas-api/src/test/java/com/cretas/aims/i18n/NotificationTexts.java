package com.cretas.aims.i18n;

import static org.mockito.ArgumentMatchers.argThat;

/**
 * 测试里匹配「键 + 参数」形式的通知：按键匹配，或把它按 zh-CN 渲染后检查标题/正文
 * （中文文案与改前硬编码逐字一致，旧断言的文字原样保留）。
 */
public final class NotificationTexts {
    private NotificationTexts() {
    }

    public static NotificationText key(String key) {
        return argThat(t -> t != null && key.equals(t.key()));
    }

    /** zh-CN 渲染后的「标题\n正文」包含所有给定片段。 */
    public static NotificationText zhHas(String... fragments) {
        return argThat(t -> {
            if (t == null) return false;
            String all = zh(t);
            for (String f : fragments) {
                if (!all.contains(f)) return false;
            }
            return true;
        });
    }

    public static String zh(NotificationText t) {
        return t.title("zh-CN") + "\n" + t.body("zh-CN");
    }
}
