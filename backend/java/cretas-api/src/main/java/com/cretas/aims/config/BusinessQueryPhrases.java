package com.cretas.aims.config;

import java.util.Optional;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** Whole-question patterns whose qualifiers are handled by the matching read tool. */
public final class BusinessQueryPhrases {

    private static final String END = "[？?。！!]*";
    private static final Pattern ORDER_PROGRESS = Pattern.compile(
            "(?:请|帮我)?(?:查(?:一下)?|看(?:一下)?)?\\h*(?:销售)?(?:订单|单号)?\\h*"
                    + "((?:[A-Z0-9]+-)*SO-[A-Z0-9]+(?:-[A-Z0-9]+)*)\\h*[,，]?\\h*"
                    + "(?:这[一笔张个]?单|这个订单|订单)?\\h*(?:到哪(?:儿|里)?了|到哪一步了|进度(?:怎么样)?|状态(?:怎么样)?)" + END,
            Pattern.CASE_INSENSITIVE);
    private static final Pattern PRODUCTION_DEMAND = Pattern.compile(
            "(?:(?:现在|今天|当前)\\h*)?(?:应该|该|要)\\h*排(?:产)?什么\\h*[,，、]\\h*排(?:产)?多少"
                    + "(?:[，,。？?\\h]*(?:这几(?:个|款)产品)?\\h*排产\\h*(?:各)?(?:需要|要)多少人\\h*[,，、]\\h*(?:排)?几(?:个)?班)?" + END);
    private static final Pattern COST_COMPOSITION = Pattern.compile(
            "([\\p{L}\\p{N}·・._（）()\\h-]{2,80}?)\\h*(?:的)?\\h*成本(?:是)?(?:怎么构成(?:的)?|构成是什么|怎么算(?:的)?)" + END);
    private static final Pattern NON_PRODUCT = Pattern.compile(
            "顺便|另外|然后|并且|同时|对比|比较|以及|操作|教程|功能|系统|修改|设置|调整|录入|更新|删除"
                    + "|全厂|全部|所有|每个|各个|最近|过去|上周|本周|上月|本月|这个月|去年|今年|今天|昨天"
                    + "|什么产品|哪些产品|哪个产品|帮我|请问|请帮|如何|怎么"
                    + "|[0-9一二两三四五六七八九十](?:年|月|日|天)");
    private static final String EXPIRY_WITHIN_DAYS =
            "(\\d{1,4}|[一二两三四五六七八九十]{1,3})\\h*天\\h*内\\h*(?:到期|过期)的";
    private static final Pattern EXPIRY_LIST = Pattern.compile(
            "(?:需要[，,]\\h*)?(?:(?:请|帮我)?查(?:看|一下)?\\h*)?(?:未来\\h*)?"
                    + EXPIRY_WITHIN_DAYS + "(?:原料|物料|原材料)?批次(?:有哪些)?" + END);
    private static final String WEEK_EXPIRY = "(?:这周|本周)\\h*(?:还?有)?哪些(?:原料|物料|原材料)\\h*(?:快|即将|要)(?:过期|到期)(?:了)?";
    private static final Pattern EXPIRY_WEEK = Pattern.compile(WEEK_EXPIRY + END);
    private static final Pattern EXPIRY_DISPOSAL = Pattern.compile(
            WEEK_EXPIRY + "[？?，,。\\h]+(?:该|应该|要)?怎么处理" + END);
    private static final String LOOKUP = "(?:(?:请(?:帮我)?|帮我|给我)\\h*)?(?:(?:查询|查看|查一下|看一下|查|看)\\h*)?";
    private static final String POLITE_PREFIX = "(?:(?:请帮我|请|帮我|给我)\\h*)?";
    private static final String READ_VERB = "(?:查询|查看|搜索|查(?:一下|一查|查)?|看(?:一下|一看|看)?)\\h*";
    private static final String NAMED_LOOKUP = "(?:请问\\h*|" + POLITE_PREFIX + ")(?:" + READ_VERB + ")?";
    private static final String ARCHIVE_LOOKUP = "(?:请问\\h*(?:" + READ_VERB + ")?|" + POLITE_PREFIX + READ_VERB + ")";
    private static final String MATERIAL_WORD = "(?:原材料|物料|原料)";
    private static final String ARCHIVE_NAME = "([^\\r\\n，,。？?；;]{0,120}?)";
    private static final String QUESTION_END = "(?:是什么|呢)?" + END;
    private static final String MATERIAL_ARCHIVE_END = "档案" + QUESTION_END;
    private static final String MATERIAL_SCOPE_WORD =
            "(?:全部|所有|哪些|各(?:个)?|每(?:个)?|当前|现有|全厂|本厂|仓库(?:里|内)?|现在|目前|的)";
    private static final String MATERIAL_SCOPE = "(?:" + MATERIAL_SCOPE_WORD + "\\h*)+";
    // Require a name boundary in the shortcut. The tools can still resolve looser phrasing after recognition.
    private static final String DELIMITED_ARCHIVE_TARGET =
            "(?:(?:“[^“”\\r\\n]+”|「[^「」\\r\\n]+」|\"[^\"\\r\\n]+\")\\h*(?:的)?"
                    + "|(?!" + MATERIAL_SCOPE + "的)[^\\r\\n，,。？?；;的]{1,120}?\\h*的)\\h*";
    private static final Pattern MATERIAL_ARCHIVE_SHORTCUT = Pattern.compile(
            ARCHIVE_LOOKUP + "(?:" + MATERIAL_WORD + "\\h*" + DELIMITED_ARCHIVE_TARGET
                    + "|" + DELIMITED_ARCHIVE_TARGET + MATERIAL_WORD + "(?:的)?\\h*)" + MATERIAL_ARCHIVE_END);
    private static final Pattern MATERIAL_ARCHIVE = Pattern.compile(
            NAMED_LOOKUP + MATERIAL_WORD + "\\h*" + ARCHIVE_NAME + "(?:的)?\\h*" + MATERIAL_ARCHIVE_END);
    private static final Pattern MATERIAL_ARCHIVE_NAME_FIRST = Pattern.compile(
            NAMED_LOOKUP + ARCHIVE_NAME + "(?:的)?\\h*" + MATERIAL_WORD + "(?:的)?\\h*" + MATERIAL_ARCHIVE_END);
    private static final Pattern MATERIAL_BATCH_NAME = Pattern.compile(
            NAMED_LOOKUP + MATERIAL_WORD + "\\h*" + ARCHIVE_NAME + "(?:的)?\\h*(?:库存|批次)(?:还有多少|有多少|有哪些)?" + END);
    private static final Pattern MATERIAL_BATCH_NAME_FIRST = Pattern.compile(
            NAMED_LOOKUP + ARCHIVE_NAME + "(?:的)?\\h*" + MATERIAL_WORD
                    + "(?:的)?\\h*(?:库存|批次)(?:还有多少|有多少|有哪些)?" + END);
    private static final String STOCK_READING = "(?:的|还有多少|还剩多少)?\\h*库存(?:还有多少|有多少|有哪些)?";
    private static final Pattern MATERIAL_STOCK_NAME = Pattern.compile(
            NAMED_LOOKUP + "(?:现在\\h*)?" + ARCHIVE_NAME + STOCK_READING + END);
    private static final Pattern MATERIAL_ARCHIVE_CUE = Pattern.compile(MATERIAL_WORD + "[^。？?]{0,512}档案");
    private static final Pattern LOOKUP_PREFIX = Pattern.compile("^" + NAMED_LOOKUP);
    private static final Pattern MATERIAL_BATCH_TARGET_CUE = Pattern.compile(
            "^(?:" + MATERIAL_WORD + "\\h*([^。？?]{1,120}?)(?:的)?\\h*(?:库存|批次)"
                    + "|([^。？?]{1,120}?)(?:的)?\\h*" + MATERIAL_WORD + "(?:的)?\\h*(?:库存|批次)"
                    + "|(?:现在\\h*)?([^。？?]{1,120}?)" + STOCK_READING + ")");
    private static final Pattern GENERAL_MATERIAL_TARGET = Pattern.compile(
            "(?:" + MATERIAL_SCOPE + "(?:" + MATERIAL_WORD + ")?|" + MATERIAL_WORD
                    + "|库存|(?:本|上|这|下)(?:个)?[月周年]"
                    + "|今天|昨天|前天|最近|近期|(?:今年|去年|[０-９0-9]{4}年)?[０-９0-9一二三四五六七八九十]+月"
                    + "(?:[０-９0-9一二三四五六七八九十]+[日号])?|[０-９0-9]{4}[-/][０-９0-9]{1,2}(?:[-/][０-９0-9]{1,2})?)(?:的)?");
    private static final String CUSTOMER_ARCHIVE_END =
            "(?:\\h*[,，]\\h*(?:有同名的)?(?:请)?(?:全部|都)列出(?:来)?)?" + QUESTION_END;
    private static final Pattern CUSTOMER_ARCHIVE_SHORTCUT = Pattern.compile(
            ARCHIVE_LOOKUP + "(?:(?:名叫|名称为|叫做)\\h*" + DELIMITED_ARCHIVE_TARGET + "客户(?:档案|资料)?"
                    + "|客户\\h*(?:(?:名叫|名称为|叫做)\\h*)?" + DELIMITED_ARCHIVE_TARGET + "(?:档案|资料)"
                    + "|" + DELIMITED_ARCHIVE_TARGET + "客户(?:的)?\\h*(?:档案|资料))" + CUSTOMER_ARCHIVE_END);
    private static final Pattern NAMED_CUSTOMER_ARCHIVE = Pattern.compile(
            NAMED_LOOKUP + "(?:名叫|名称为|叫做)\\h*" + ARCHIVE_NAME + "(?:的)?\\h*客户(?:档案|资料)?" + CUSTOMER_ARCHIVE_END);
    private static final Pattern CUSTOMER_ARCHIVE = Pattern.compile(
            NAMED_LOOKUP + "客户\\h*(?:名叫|名称为|叫做)?\\h*" + ARCHIVE_NAME + "(?:的)?\\h*(?:档案|资料)" + CUSTOMER_ARCHIVE_END);
    private static final Pattern CUSTOMER_ARCHIVE_NAME_FIRST = Pattern.compile(
            NAMED_LOOKUP + ARCHIVE_NAME + "(?:的)?\\h*客户(?:的)?\\h*(?:档案|资料)" + CUSTOMER_ARCHIVE_END);
    private static final Pattern CUSTOMER_ARCHIVE_CUE = Pattern.compile(
            "(?:名叫|名称为|叫做|客户)[^。？?]{0,512}(?:档案|资料)");
    private static final Pattern CUSTOMER_SEARCH_NAME = Pattern.compile(
            NAMED_LOOKUP + "客户\\h*(?:名叫|名称为|叫做)?\\h*" + ARCHIVE_NAME + END);
    private static final Pattern CUSTOMER_LIST = Pattern.compile(
            "(?:" + NAMED_LOOKUP + "(?:所有|全部|本厂)?\\h*客户(?:名单|列表)?(?:有哪些)?"
                    + "|(?:有哪些|列出)(?:全部|所有)?客户(?:名单|列表)?)" + END);
    private static final Pattern NAME_HAS_OTHER_REQUEST = Pattern.compile(
            "顺便|另外|然后|并且|同时|以及|再查|再列|[、:：]|(?<=.)[和与跟及](?=.)"
                    + "|新增|新建|创建|添加|更新|修改|编辑|更正|补填|补录|修订|删除|移除|录入|导入|导出|停用|启用|维护"
                    + "|提交|发送|审核|审批|合并|归档|同步|打印"
                    + "|报废|风险|应收|应付|账款|余额|信用|成本|毛利|库存|批次|价格|报价|采购|销售|订单"
                    + "|统计|分析|质检|排产|对账|跟进|发货|退货|预警|付款|收款|盘点"
                    + "|查询|查看|查找|搜索|列出|对比|比较|[？?!！\\r\\n]");
    private static final Pattern QUOTED_NAME = Pattern.compile("“([^“”]+)”|「([^「」]+)」|\"([^\"]+)\"");
    private static final Pattern QUOTE = Pattern.compile("[“”「」\"]");
    private static final Pattern QUANTITY_RANKING = Pattern.compile(
            LOOKUP + "(?:(?:本月|上个月|上月|这个月|当月|本周|这周|上周|今年|去年|近\\h*\\d+\\h*天)的?\\h*)?"
                    + "产品销售(?:排行|排名)\\h*[,，]?\\h*按(?:销售)?(?:数量|销量|件数)(?:排序|排)"
                    + "(?:\\h*[,，]?\\h*不按(?:销售)?金额(?:排)?)?(?:\\h*[,，]?\\h*有哪些)?" + END);

    private BusinessQueryPhrases() {
    }

    public static Optional<String> intentCode(String input) {
        String text = input.strip();
        if (salesOrderNumber(text).isPresent()) return Optional.of("ORDER_STATUS");
        if (productionDemandQuestion(text)) return Optional.of("PRODUCTION_DEMAND_ANALYSIS");
        if (EXPIRY_DISPOSAL.matcher(text).matches()) return Optional.of("MATERIAL_DISPOSAL_RECOMMENDATION");
        if (EXPIRY_LIST.matcher(text).matches() || EXPIRY_WEEK.matcher(text).matches()) {
            return Optional.of("MATERIAL_EXPIRING_ALERT");
        }
        if (MATERIAL_ARCHIVE_SHORTCUT.matcher(text).matches() && materialArchiveName(text).isPresent()) {
            return Optional.of("MATERIAL_BATCH_QUERY");
        }
        if (CUSTOMER_ARCHIVE_SHORTCUT.matcher(text).matches() && customerArchiveName(text).isPresent()) {
            return Optional.of("CUSTOMER_SEARCH");
        }
        if (QUANTITY_RANKING.matcher(text).matches()) return Optional.of("PRODUCT_PRODUCT_SALES_RANKING");
        return Optional.empty();
    }

    public static Optional<String> materialArchiveName(String input) {
        return archiveName(MATERIAL_ARCHIVE, input).or(() -> archiveName(MATERIAL_ARCHIVE_NAME_FIRST, input));
    }

    public static Optional<String> materialBatchName(String input) {
        return materialBatchTarget(input).flatMap(BusinessQueryPhrases::singleName);
    }

    /** Before validation, so batch tools can distinguish a status-only request from a material name. */
    public static Optional<String> materialBatchTarget(String input) {
        return argument(MATERIAL_BATCH_NAME, input).filter(BusinessQueryPhrases::specificMaterialTarget)
                .or(() -> argument(MATERIAL_BATCH_NAME_FIRST, input).filter(BusinessQueryPhrases::specificMaterialTarget))
                .or(() -> argument(MATERIAL_STOCK_NAME, input).filter(BusinessQueryPhrases::specificMaterialTarget));
    }

    public static boolean mentionsNamedMaterialBatch(String input) {
        if (input == null) return false;
        Matcher matcher = MATERIAL_BATCH_TARGET_CUE.matcher(LOOKUP_PREFIX.matcher(input.strip()).replaceFirst(""));
        if (!matcher.find()) return false;
        String target = matcher.group(1) != null ? matcher.group(1) : matcher.group(2);
        return specificMaterialTarget(target != null ? target : matcher.group(3));
    }

    public static boolean mentionsMaterialArchive(String input) {
        return input != null && MATERIAL_ARCHIVE_CUE.matcher(input.strip()).find();
    }

    public static Optional<String> customerArchiveName(String input) {
        return archiveName(NAMED_CUSTOMER_ARCHIVE, input).or(() -> archiveName(CUSTOMER_ARCHIVE, input))
                .or(() -> archiveName(CUSTOMER_ARCHIVE_NAME_FIRST, input));
    }

    public static boolean mentionsCustomerArchive(String input) {
        return input != null && CUSTOMER_ARCHIVE_CUE.matcher(input.strip()).find();
    }

    public static Optional<String> customerSearchName(String input) {
        return archiveName(CUSTOMER_SEARCH_NAME, input)
                .filter(name -> !isCustomerListQuestion(input));
    }

    public static boolean isCustomerListQuestion(String input) {
        return input != null && CUSTOMER_LIST.matcher(input.strip()).matches();
    }

    private static boolean specificMaterialTarget(String name) {
        return !name.isBlank() && !GENERAL_MATERIAL_TARGET.matcher(name.strip()).matches();
    }

    private static Optional<String> archiveName(Pattern pattern, String input) {
        return argument(pattern, input).flatMap(BusinessQueryPhrases::singleName);
    }

    private static Optional<String> singleName(String value) {
        Matcher quoted = QUOTED_NAME.matcher(value);
        if (quoted.matches()) {
            int group = quoted.group(1) != null ? 1 : quoted.group(2) != null ? 2 : 3;
            return Optional.of(quoted.group(group).strip()).filter(name -> !name.isBlank());
        }
        return Optional.of(value).filter(name -> !name.isBlank() && !NAME_HAS_OTHER_REQUEST.matcher(name).find()
                && !QUOTE.matcher(name).find());
    }

    public static Optional<String> salesOrderNumber(String input) {
        return argument(ORDER_PROGRESS, input);
    }

    public static boolean productionDemandQuestion(String input) {
        return input != null && PRODUCTION_DEMAND.matcher(input.strip()).matches();
    }

    public static Optional<String> costProductName(String input) {
        return argument(COST_COMPOSITION, input)
                .filter(name -> !name.isBlank() && !NON_PRODUCT.matcher(name).find());
    }

    private static Optional<String> argument(Pattern pattern, String input) {
        if (input == null) return Optional.empty();
        Matcher matcher = pattern.matcher(input.strip());
        return matcher.matches() ? Optional.of(matcher.group(1).strip()) : Optional.empty();
    }
}
