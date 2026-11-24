package com.cretas.aims.ai.tool.impl.material;

import com.cretas.aims.ai.tool.AbstractBusinessTool;
import com.cretas.aims.ai.tool.NamedReadQuery;
import com.cretas.aims.ai.tool.SameNameMatches;
import com.cretas.aims.ai.tool.TimeRangeFilter;
import com.cretas.aims.config.NamedReadPhrases;
import com.cretas.aims.dto.ai.IntentExecuteRequest;
import com.cretas.aims.dto.common.PageRequest;
import com.cretas.aims.dto.common.PageResponse;
import com.cretas.aims.dto.material.MaterialBatchDTO;
import com.cretas.aims.dto.material.MaterialBatchListFilter;
import com.cretas.aims.entity.enums.MaterialBatchStatus;
import com.cretas.aims.service.MaterialBatchService;
import com.cretas.aims.service.entity.EntityKind;
import com.cretas.aims.service.entity.FactoryEntityResolver;
import com.cretas.aims.util.DateRangeUtils;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Component;

import java.time.LocalDate;
import java.time.Clock;
import java.time.format.DateTimeParseException;
import java.util.*;
import java.util.regex.Pattern;

/**
 * 原料批次查询工具
 *
 * 提供原料批次的分页查询功能，支持按批次号、原料类型、状态等条件筛选。
 * 作为查询类Tool，无必需参数，所有参数均为可选。
 *
 * @author Cretas Team
 * @version 1.0.0
 * @since 2026-01-07
 */
@Slf4j
@Component
public class MaterialBatchQueryTool extends AbstractBusinessTool {

    private static final String READ_VERB = "(?:(?:请帮我|请|帮我|给我)\\h*)?"
            + "(?:查询|查看|查一下|看一下|查一查|看一看|查查|看看|看下|列出|查|看)\\h*";
    private static final String MATERIAL = "(?:物料|原材料|原料)";
    private static final String TARGET = "[\\p{L}\\p{N}\\p{Zs}·・._()（）/~～—–\\-]";
    private static final Pattern BATCH_OF_MATERIAL = Pattern.compile(
            "^(?:" + READ_VERB + ")?(?<name>" + TARGET + "{0,120}?)\\h*的\\h*"
                    + "(?<kind>" + MATERIAL + ")?批次(?:有哪些)?[？?。！!]*$");
    private static final Pattern BATCH_WITH_MATERIAL_PREFIX = Pattern.compile(
            "^" + READ_VERB + MATERIAL + "\\h*(?<name>" + TARGET + "{1,120}?)\\h*批次(?:有哪些)?[？?。！!]*$");
    private static final Pattern EXPLICIT_MATERIAL_NAME = Pattern.compile(
            "^[^，,]+(?:物料|原料|原材料)批次[，,]\\h*(?:物料|原料|原材料)名称(?:是|为)\\h*[:：]?\\h*"
                    + "(?<name>[^，,。？?！!]{1,120})[。？?！!]*$");
    private static final Pattern GROUP_OR_FILTER = Pattern.compile(
            "^(?:(?:本厂|全厂|所有|全部|当前|现有|各类|各个|在库|仓库(?:里|内)?)+|" +
                    "(?:保质期|剩余保质期|到期|过期|临期|快到期|即将到期|库存|状态|批次号|批号).*)" + MATERIAL + "?$");
    private static final Pattern MISSING_NAME = Pattern.compile(
            "^(?:这|那|哪|某|该|指定)(?:个|种|项|一批)?" + MATERIAL + "?$|^" + MATERIAL + "?$");
    private static final Pattern DATE_JOIN = Pattern.compile("\\h*(?:到|至(?!今)|[~～—–])\\h*");
    private static final String BATCH_CODE = "[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)+";
    private static final Pattern EXPLICIT_BATCH_CODE = Pattern.compile(
            "^(?:" + READ_VERB + ")?(?:批次号|批号)(?:为|是)?\\h*[:：]?\\h*(" + BATCH_CODE + ")[？?。！!]*$");
    private static final Pattern NATURAL_BATCH_CODE = Pattern.compile(BATCH_CODE);

    @Autowired
    private MaterialBatchService materialBatchService;

    @Autowired
    private FactoryEntityResolver entityResolver;

    private Clock receiptClock = Clock.systemDefaultZone();

    public static Optional<String> spokenBatchNumber(String input) {
        if (input == null) return Optional.empty();
        String text = input.strip();
        var explicit = EXPLICIT_BATCH_CODE.matcher(text);
        if (explicit.matches()) return Optional.of(explicit.group(1));
        var natural = BATCH_OF_MATERIAL.matcher(text);
        if (!natural.matches() || natural.group("kind") != null) return Optional.empty();
        String code = natural.group("name").strip();
        return NATURAL_BATCH_CODE.matcher(code).matches() && !code.regionMatches(true, 0, "RM-", 0, 3)
                ? Optional.of(code) : Optional.empty();
    }

    public static boolean isNamedBatchQuestion(String input) {
        return batchName(input).isPresent();
    }

    private static Optional<String> batchName(String input) {
        if (input == null) return Optional.empty();
        String text = input.strip();
        var explicit = EXPLICIT_MATERIAL_NAME.matcher(text);
        if (explicit.matches()) return Optional.of(explicit.group("name").strip());
        if (!NamedReadPhrases.explicitNames(text, NamedReadPhrases.Domain.MATERIAL).isEmpty()) return Optional.empty();
        var match = BATCH_OF_MATERIAL.matcher(text);
        if (!match.matches()) {
            match = BATCH_WITH_MATERIAL_PREFIX.matcher(text);
            if (!match.matches()) return Optional.empty();
        }
        String name = match.group("name").strip();
        if (GROUP_OR_FILTER.matcher(name).matches() || isBatchStatus(name)
                || parseReceiptQuestion(input).isPresent() || spokenBatchNumber(input).isPresent()) {
            return Optional.empty();
        }
        return Optional.of(name);
    }

    public record ReceiptQuestion(String qualifier, boolean inbound) {}

    public static Optional<ReceiptQuestion> parseReceiptQuestion(String input) {
        if (input == null) return Optional.empty();
        var match = BATCH_OF_MATERIAL.matcher(input.strip());
        if (!match.matches()) return Optional.empty();
        String qualifier = match.group("name").strip();
        boolean inbound = qualifier.endsWith("入库") && match.group("kind") != null;
        String date = qualifier.replaceFirst("\\h*入库$", "");
        return TimeRangeFilter.isStandaloneTimeExpression(date) || relativeBoundaryPair(DATE_JOIN.split(date, 2))
                ? Optional.of(new ReceiptQuestion(date, inbound)) : Optional.empty();
    }

    private static boolean relativeBoundaryPair(String[] endpoints) {
        return endpoints.length == 2 && TimeRangeFilter.isStandaloneTimeExpression(endpoints[0])
                && TimeRangeFilter.isStandaloneTimeExpression(endpoints[1]);
    }

    private DateRangeUtils.DateRange requestedReceiptDates(String qualifier) {
        LocalDate today = LocalDate.now(receiptClock);
        String[] endpoints = DATE_JOIN.split(qualifier, 2);
        if (relativeBoundaryPair(endpoints) && !TimeRangeFilter.isStandaloneTimeExpression(qualifier)) {
            return DateRangeUtils.range(TimeRangeFilter.orderRangeFromSentence(endpoints[0], today).getStartDate(),
                    TimeRangeFilter.orderRangeFromSentence(endpoints[1], today).getEndDate());
        }
        return TimeRangeFilter.orderRangeFromSentence(qualifier, today);
    }

    public void bindReceiptWindow(ReceiptQuestion question, Map<String, Object> params) {
        var range = requestedReceiptDates(question.qualifier());
        if (range.getStartDate().isAfter(range.getEndDate())) {
            throw new DateTimeParseException("入库开始日期晚于结束日期", question.qualifier(), 0);
        }
        String from = range.getStartDate().toString();
        String to = range.getEndDate().toString();
        params.put("startDate", from);
        params.put("endDate", to);
        params.put(TimeRangeFilter.SAID, from + "~" + to);
    }

    private static boolean isBatchStatus(String qualifier) {
        String normalized = MaterialBatchStatusPhrase.normalizeParam(qualifier.replaceFirst("状态$", "").strip());
        return Arrays.stream(MaterialBatchStatus.values()).anyMatch(status -> status.name().equals(normalized));
    }

    public static boolean requiresBatchName(String input) {
        return batchName(input).filter(name -> MISSING_NAME.matcher(name).matches()).isPresent();
    }

    @Override
    public String getToolName() {
        return "material_batch_query";
    }

    @Override
    public String getDescription() {
        return "查询原料批次列表。支持按入库日期、批次号、物料名称、原料类型ID、状态筛选和分页。" +
                "适用场景：今天入库的物料批次、查找指定物料的批次。";
    }

    @Override
    public ActionType getActionType() {
        return ActionType.READ;
    }

    @Override
    public RiskLevel getRiskLevel() {
        return RiskLevel.LOW;
    }

    @Override
    public boolean supportsPreview() {
        return false;
    }

    @Override
    public boolean requiresPermission() {
        return true;
    }

    @Override
    public boolean hasPermission(String userRole) {
        return false;
    }

    @Override
    public Set<String> getRequiredPermissions() {
        return Set.of(
                "warehouse:read",
                "warehouse:read_write",
                "inventory:read",
                "inventory:read_write");
    }

    @Override
    public String getVersion() {
        return "1.0.0";
    }

    @Override
    public Set<String> getDomainTags() {
        return Set.of("material");
    }

    @Override
    public Map<String, Object> getParametersSchema() {
        Map<String, Object> schema = new HashMap<>();
        schema.put("type", "object");

        Map<String, Object> properties = new HashMap<>();

        // batchNumber: 批次号（可选）
        Map<String, Object> batchNumber = new HashMap<>();
        batchNumber.put("type", "string");
        batchNumber.put("description", "批次号，支持模糊查询");
        properties.put("batchNumber", batchNumber);

        // materialTypeId: 原料类型ID（可选）
        Map<String, Object> materialTypeId = new HashMap<>();
        materialTypeId.put("type", "string");
        materialTypeId.put("description", "原料类型ID，精确匹配");
        properties.put("materialTypeId", materialTypeId);

        // materialName: 用户说的原料名 (2026-11-17 F006「现在牛前腱还有多少库存？」没按物料过滤, 回了全部 84 条)
        Map<String, Object> materialName = new HashMap<>();
        materialName.put("type", "string");
        materialName.put("description", "原料名称（用户说了哪种原料就填它，如「牛前腱」；按本厂原料主数据解析后筛选）");
        properties.put("materialName", materialName);

        // status: 状态（可选）
        // 状态词表 (含「即将过期」等要换个问法的说法): 对话里说的状态由 AbstractBusinessTool 统一认 (StatusFilter)
        // enum 取自批次状态枚举本身: 以前手写的列表里有不存在的状态、又漏了 DEPLETED。
        properties.put("status", MaterialBatchStatusPhrase.property());

        // page: 页码（可选，默认1）
        Map<String, Object> page = new HashMap<>();
        page.put("type", "integer");
        page.put("description", "页码，从1开始");
        page.put("default", 1);
        page.put("minimum", 1);
        properties.put("page", page);

        // size: 每页数量（可选，默认10）
        Map<String, Object> size = new HashMap<>();
        size.put("type", "integer");
        size.put("description", "每页记录数");
        size.put("default", 10);
        size.put("minimum", 1);
        size.put("maximum", 100);
        properties.put("size", size);

        // startDate: 入库日期开始（可选，格式 YYYY-MM-DD）
        Map<String, Object> startDate = new HashMap<>();
        startDate.put("type", "string");
        startDate.put("format", "date");
        startDate.put("description", "入库日期开始（含），格式：YYYY-MM-DD");
        properties.put("startDate", startDate);

        // endDate: 入库日期结束（可选，格式 YYYY-MM-DD）
        Map<String, Object> endDate = new HashMap<>();
        endDate.put("type", "string");
        endDate.put("format", "date");
        endDate.put("description", "入库日期结束（含），格式：YYYY-MM-DD");
        properties.put("endDate", endDate);

        schema.put("properties", properties);

        // 查询类Tool无必需参数
        schema.put("required", Collections.emptyList());

        return schema;
    }

    /**
     * 查询类Tool无必需参数
     */
    @Override
    protected List<String> getRequiredParameters() {
        return Collections.emptyList();
    }

    public boolean matchesArchiveTarget(String factoryId, String name) {
        return !entityResolver.materialReadCatalog(factoryId).resolveExact(name).matches().isEmpty();
    }

    @Override
    protected Map<String, Object> doExecute(String factoryId, Map<String, Object> params, Map<String, Object> context) throws Exception {
        log.info("执行原料批次查询 - 工厂ID: {}, 参数: {}", factoryId, params);

        String input = context.get("request") instanceof IntentExecuteRequest request
                ? request.getUserInput() : getString(params, "originalUserInput", getString(params, "userInput"));
        var dateQualifier = parseReceiptQuestion(input);
        // 解析分页参数
        Integer page = getInteger(params, "page", 1);
        Integer size = getInteger(params, "size", 10);

        // 解析筛选参数
        String batchNumber = getString(params, "batchNumber");
        if (batchNumber == null || batchNumber.isBlank()) batchNumber = spokenBatchNumber(input).orElse(null);
        String materialTypeId = getString(params, "materialTypeId");
        String materialName = getString(params, "materialName");
        String status = getString(params, "status");
        FactoryEntityResolver.Resolution named = null;
        if (materialTypeId == null || materialTypeId.isBlank()) {
            if (materialName != null && !materialName.isBlank()) {
                named = entityResolver.resolve(factoryId, EntityKind.MATERIAL, materialName);
            } else if (input != null && !input.isBlank() && dateQualifier.isEmpty()
                    && (batchNumber == null || batchNumber.isBlank())) {
                var catalog = entityResolver.materialReadCatalog(factoryId);
                var target = batchName(input);
                if (target.isPresent()) {
                    if (requiresBatchName(input)) {
                        throw new com.cretas.aims.exception.BusinessException(400, "请说清要查询的物料名称。");
                    }
                    named = catalog.resolveExact(target.get());
                    materialName = named.query();
                } else {
                    var query = NamedReadQuery.resolve(input, NamedReadPhrases.Domain.MATERIAL, catalog);
                    if (query.targets().size() > 1) {
                        return SameNameMatches.archiveNameRequired("物料");
                    }
                    if (!query.targets().isEmpty()) {
                        named = query.targets().get(0);
                        if (query.archive()) {
                            return SameNameMatches.archiveResult("物料", named, matchesOf(named));
                        }
                        materialName = named.query();
                    }
                }
            }
        }
        if (named != null) {
            if (named.status() == FactoryEntityResolver.Status.UNIQUE) {
                materialTypeId = named.unique().orElseThrow().id();
            } else {
                Map<String, Object> result = new LinkedHashMap<>();
                if (!SameNameMatches.annotateSuggestions(result, "原料", named)) {
                    SameNameMatches.annotate(result, "原料", named, matchesOf(named));
                }
                result.put("data", Map.of("materialName", named.query(), "matchCount", named.matches().size(),
                        "suggestionCount", named.suggestions().size()));
                result.put("message", SameNameMatches.reply(result));
                return result;
            }
        }
        // ERP-S6-10: 对话里说的状态 (「已用完」) 已由 AbstractBusinessTool 按 status 词表认成代码放进 params;
        // 说了却认不出的在那里就 400 了, 不会静默变成「不限状态」。
        if (dateQualifier.isPresent() && (params.get("startDate") == null || params.get("endDate") == null)) {
            try {
                bindReceiptWindow(dateQualifier.get(), params);
            } catch (DateTimeParseException invalid) {
                throw new com.cretas.aims.exception.BusinessException(400, "入库日期无效，请核对开始和结束日期。");
            }
        }

        // 解析日期参数
        LocalDate startDate = parseDate(getString(params, "startDate"));
        LocalDate endDate = parseDate(getString(params, "endDate"));
        if (startDate != null || endDate != null) {
            log.info("日期过滤条件: {} ~ {}", startDate, endDate);
        }

        // 构建分页请求
        PageRequest pageRequest = new PageRequest();
        pageRequest.setPage(page);
        pageRequest.setSize(size);

        // 设置筛选条件
        if (batchNumber != null && !batchNumber.trim().isEmpty()) {
            pageRequest.setKeyword(batchNumber);
        }
        if (status != null && !status.trim().isEmpty()) {
            pageRequest.setStatus(status);
        }

        // 调用服务获取数据
        // 原料类型 / 入库日期与状态一样交给数据库在分页之前过滤 (ERP-S6-02):
        // 以前是查回一页再在这一页里筛, 匹配项在第 2 页以后就读成「没有」, 总数也是错的。
        PageResponse<MaterialBatchDTO> pageResponse = materialBatchService.getMaterialBatchList(
                factoryId, pageRequest, new MaterialBatchListFilter(
                        materialTypeId != null && !materialTypeId.trim().isEmpty() ? materialTypeId.trim() : null,
                        startDate, endDate));
        if (pageResponse == null) {
            // ⛔ 不当成「0 条」: 服务没给出分页结果就是没查到, 明确报错而不是空列表或 NPE
            throw new IllegalStateException("原料批次查询没有返回分页结果 (factoryId=" + factoryId + ")");
        }

        List<MaterialBatchDTO> content = pageResponse.getContent();

        // 构建返回结果
        Map<String, Object> result = buildPageResult(
                content != null ? content : Collections.emptyList(),
                pageResponse.getTotalElements() != null ? pageResponse.getTotalElements() : 0L,
                pageResponse.getTotalPages() != null ? pageResponse.getTotalPages() : 0,
                page
        );

        // Keep the service's actual page size so server-owned pagination never infers it from the row count.
        result.put("size", pageResponse.getSize() != null ? pageResponse.getSize() : size);

        // 添加查询条件摘要
        Map<String, Object> queryConditions = new HashMap<>();
        if (batchNumber != null) queryConditions.put("batchNumber", batchNumber);
        if (materialTypeId != null) queryConditions.put("materialTypeId", materialTypeId);
        if (materialName != null) queryConditions.put("materialName", materialName);
        if (status != null) queryConditions.put("status", status);
        if (startDate != null) queryConditions.put("startDate", startDate.toString());
        if (endDate != null) queryConditions.put("endDate", endDate.toString());
        result.put("queryConditions", queryConditions);
        // totalElements 用数据库给的真实总数 (buildPageResult 已写入); ⛔ 不再改成「本页条数」

        log.info("原料批次查询完成 - 总记录数: {}, 当前页: {}",
                pageResponse.getTotalElements(), page);

        return result;
    }

    private static List<SameNameMatches.Match> matchesOf(FactoryEntityResolver.Resolution resolution) {
        return resolution.matches().stream().map(candidate -> SameNameMatches.matchOf(candidate, null)).toList();
    }

    /**
     * 解析日期字符串
     *
     * @param dateStr 日期字符串 (YYYY-MM-DD)
     * @return LocalDate 或 null
     */
    private LocalDate parseDate(String dateStr) {
        if (dateStr == null || dateStr.trim().isEmpty()) {
            return null;
        }
        try {
            return LocalDate.parse(dateStr.trim());
        } catch (DateTimeParseException e) {
            // ⛔ 不静默当成「不限日期」: 那会把一个按日期查的问题答成全部批次
            throw new com.cretas.aims.exception.BusinessException(400,
                    "无法识别的日期: " + dateStr.trim())
                    .withHint("日期请用 YYYY-MM-DD, 例如 2026-11-03");
        }
    }

    /** spec §8.2 只读查询, 无副作用 */
    @Override
    public AccessMode getAccessMode() {
        return AccessMode.READ;
    }
}
