package com.cretas.aims.ai.tool.impl.report;

import com.cretas.aims.ai.tool.AbstractBusinessTool;
import com.cretas.aims.ai.tool.impl.production.ProductionReadWindow;
import com.cretas.aims.repository.ProductionBatchRepository;
import com.cretas.aims.service.ReportService;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Component;

import java.time.LocalDate;
import java.time.format.DateTimeFormatter;
import java.util.*;

/**
 * Production Report Tool
 *
 * Reports factory output trends or a distinct count of batches created in the applied period.
 *
 * @author Cretas Team
 * @version 1.0.0
 * @since 2026-01-07
 */
@Slf4j
@Component
public class ReportProductionTool extends AbstractBusinessTool {

    @Autowired
    private ReportService reportService;

    @Autowired
    private ProductionBatchRepository batchRepository;

    @Override
    public String getToolName() {
        return "report_production";
    }

    @Override
    public String getDescription() {
        return "生产总产量与日产量趋势，或按创建时间统计生产批次数（PRODUCTION_BATCH_COUNT_QUERY）。"
                + "实际产线产出排行和未完成生产计划使用各自的工具。";
    }

    @Override
    public Map<String, Object> getParametersSchema() {
        Map<String, Object> schema = new HashMap<>();
        schema.put("type", "object");

        Map<String, Object> properties = new HashMap<>();

        ProductionReadWindow.addParameters(properties, "week");

        schema.put("properties", properties);
        schema.put("required", Collections.emptyList());

        return schema;
    }

    @Override
    protected List<String> getRequiredParameters() {
        return Collections.emptyList();
    }

    @Override
    protected Map<String, Object> doExecute(String factoryId, Map<String, Object> params, Map<String, Object> context) throws Exception {
        log.info("执行生产报表查询 - 工厂ID: {}, 参数: {}", factoryId, params);

        // 解析时间参数
        boolean countOnly = "PRODUCTION_BATCH_COUNT_QUERY".equals(getString(params, "intentCode"));
        String period = getString(params, "period", countOnly ? "month" : "week");
        String startDateStr = getString(params, "startDate");
        String endDateStr = getString(params, "endDate");

        // 计算日期范围
        var window = ProductionReadWindow.resolve(period, startDateStr, endDateStr, LocalDate.now());
        LocalDate startDate = window.start();
        LocalDate endDate = window.end();

        if (countOnly) {
            long count = batchRepository.countVisibleCreatedBatches(factoryId, startDate.atStartOfDay(),
                    endDate.plusDays(1).atStartOfDay());
            return buildSimpleResult(window.dates() + "按批次创建时间统计，共 " + count
                    + " 个生产批次。已取消、软删和内部在制批次不计。",
                    Map.of("batchCount", count, "dateAxis", "createdAt",
                            "startDate", startDate.toString(), "endDate", endDate.toString()));
        }

        // 调用服务获取生产报表数据
        Map<String, Object> productionData = reportService.getProductionReport(factoryId, startDate, endDate);

        // 构建返回结果
        Map<String, Object> result = new HashMap<>();
        result.put("reportType", "PRODUCTION");
        result.put("period", window.period());
        result.put("startDate", startDate.format(DateTimeFormatter.ISO_DATE));
        result.put("endDate", endDate.format(DateTimeFormatter.ISO_DATE));
        result.put("generatedAt", LocalDate.now().format(DateTimeFormatter.ISO_DATE));
        result.put("data", productionData);

        // 添加查询条件摘要
        Map<String, Object> queryConditions = new HashMap<>();
        queryConditions.put("period", window.period());
        queryConditions.put("startDate", startDate.format(DateTimeFormatter.ISO_DATE));
        queryConditions.put("endDate", endDate.format(DateTimeFormatter.ISO_DATE));
        result.put("queryConditions", queryConditions);

        log.info("生产报表查询完成 - 工厂ID: {}, 日期范围: {} ~ {}", factoryId, startDate, endDate);

        return result;
    }

    @Override
    protected String getParameterQuestion(String paramName) {
        Map<String, String> questions = Map.of(
            "period", "请问您想查看哪个时间段的生产数据？可选：今日、本周、本月、本季度、本年。",
            "startDate", "请问报表的开始日期是？（格式：yyyy-MM-dd）",
            "endDate", "请问报表的结束日期是？（格式：yyyy-MM-dd）"
        );
        return questions.get(paramName);
    }

    @Override
    protected String getParameterDisplayName(String paramName) {
        Map<String, String> displayNames = Map.of(
            "period", "时间周期",
            "startDate", "开始日期",
            "endDate", "结束日期"
        );
        return displayNames.getOrDefault(paramName, paramName);
    }

    /** spec §8.2 只读查询, 无副作用 */
    @Override
    public AccessMode getAccessMode() {
        return AccessMode.READ;
    }

    /**
     * S6 gated-data rule (2026-11-03): its data is served by endpoints gated with these codes (any-of), so the AI path admits the same callers;
     * pinned by GatedDataToolAiPathPermissionTest (strict sweep).
     */
    @Override
    public java.util.Set<String> getRequiredPermissions() {
        return java.util.Set.of("dashboard:read", "dashboard:read_write", "finance:read", "finance:read_write", "inventory:read", "inventory:read_write", "procurement:price:view", "production:read", "production:read_write", "quality:read", "quality:read_write", "warehouse:read", "warehouse:read_write");
    }
}
