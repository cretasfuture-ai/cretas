package com.cretas.aims.i18n;

import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.util.Map;
import java.util.Properties;
import java.util.concurrent.ConcurrentHashMap;

/**
 * 系统自己生成、给人看的文案（通知、导出）的消息目录。
 *
 * <p>资源在 {@code i18n/<bundle>_<locale>.properties}（UTF-8），占位符 {@code {0}}、{@code {1}}…
 * 用简单替换，不走 MessageFormat（意大利语撇号会被它吞掉）。数字、日期由调用方先格式化成字符串。
 * 目标语言缺键时退回 zh-CN；zh-CN 也缺键直接抛错，不返回键名假装成文案。
 * 用户/客户自由文本（备注、产品名、批号…）只作为参数原样传入，不在这里翻译。
 */
public final class OutputMessages {
    private static final Map<String, Properties> CACHE = new ConcurrentHashMap<>();

    private OutputMessages() {
    }

    public static String render(String bundle, String language, String key, Object... args) {
        String lang = SupportedLocale.factoryDefault(language);
        String template = load(bundle, lang).getProperty(key);
        if (template == null) template = load(bundle, SupportedLocale.DEFAULT).getProperty(key);
        if (template == null) {
            throw new IllegalStateException("缺少消息目录键: " + bundle + "/" + key);
        }
        return substitute(template, args, lang);
    }

    public static boolean has(String bundle, String language, String key) {
        return load(bundle, SupportedLocale.factoryDefault(language)).getProperty(key) != null;
    }

    /** 测试用：返回某语言目录里的全部键。 */
    public static java.util.Set<String> keys(String bundle, String language) {
        return load(bundle, SupportedLocale.factoryDefault(language)).stringPropertyNames();
    }

    public static String template(String bundle, String language, String key) {
        return load(bundle, SupportedLocale.factoryDefault(language)).getProperty(key);
    }

    private static String substitute(String template, Object[] args, String lang) {
        if (args == null || args.length == 0) return template;
        StringBuilder out = new StringBuilder(template.length() + 16);
        for (int i = 0; i < template.length(); i++) {
            char c = template.charAt(i);
            if (c == '{') {
                int close = template.indexOf('}', i);
                if (close > i + 1) {
                    String idx = template.substring(i + 1, close);
                    if (idx.chars().allMatch(Character::isDigit)) {
                        int n = Integer.parseInt(idx);
                        if (n < args.length) {
                            out.append(argText(args[n], lang));
                            i = close;
                            continue;
                        }
                    }
                }
            }
            out.append(c);
        }
        return out.toString();
    }

    /** 参数可以是 {@code Function<String,?>}：按渲染语言延迟求值（参数本身也是系统文案时用）。 */
    @SuppressWarnings("unchecked")
    private static String argText(Object arg, String lang) {
        if (arg instanceof java.util.function.Function<?, ?> f) {
            arg = ((java.util.function.Function<String, ?>) f).apply(lang);
        }
        return arg == null ? "-" : String.valueOf(arg);
    }

    private static Properties load(String bundle, String language) {
        return CACHE.computeIfAbsent(bundle + "_" + language, name -> {
            Properties props = new Properties();
            String path = "i18n/" + name + ".properties";
            try (InputStream in = OutputMessages.class.getClassLoader().getResourceAsStream(path)) {
                if (in == null) throw new IllegalStateException("缺少消息目录文件: " + path);
                props.load(new InputStreamReader(in, StandardCharsets.UTF_8));
            } catch (IOException e) {
                throw new IllegalStateException("读取消息目录失败: " + path, e);
            }
            return props;
        });
    }
}
