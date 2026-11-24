package com.cretas.aims.ai.tool.impl.material;

import com.cretas.aims.ai.tool.TimeRangeFilter;
import com.cretas.aims.ai.tool.ToolRbacGuard;
import com.cretas.aims.dto.common.PageRequest;
import com.cretas.aims.dto.material.MaterialBatchListFilter;
import com.cretas.aims.entity.inventory.FinishedGoodsBatch;
import com.cretas.aims.exception.BusinessException;
import com.cretas.aims.repository.inventory.FinishedGoodsBatchRepository;
import com.cretas.aims.security.AuthenticatedActor;
import com.cretas.aims.security.BusinessRowScope;
import com.cretas.aims.service.MaterialBatchService;
import com.cretas.aims.util.DateRangeUtils.DateRange;
import lombok.RequiredArgsConstructor;
import org.springframework.data.domain.Sort;
import org.springframework.stereotype.Component;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Transactional;

import java.math.BigDecimal;
import java.time.LocalDate;
import java.time.format.DateTimeParseException;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Optional;
import java.util.TreeMap;
import java.util.regex.Pattern;
import java.util.stream.Collectors;

@Component
@RequiredArgsConstructor
public class InboundWeightSummary {
    private static final Pattern QUESTION = Pattern.compile(
            "^(?:(?:请问|查询|查看|查一下|统计)\\h*)?"
                    + "(?<period>(?:今天|今日|昨天|昨日|前天|本周|这周|上周|本月|当月|这个月|上月|上个月|"
                    + "本季度|上季度|今年|去年|(?:最近|过去|近)\\h*\\d{1,3}\\h*天|"
                    + "\\d{4}-\\d{1,2}-\\d{1,2}(?:\\h*[至到~]\\h*\\d{4}-\\d{1,2}-\\d{1,2})?))"
                    + "(?:期间)?(?:的)?\\h*(?<kind>原材料|原料|物料|成品)?\\h*"
                    + "入库(?:的)?(?:总|合计)?重量(?:是多少|有多少|多少)?(?:公斤|千克|kg|克|斤|吨)?[？?。]*$");
    private static final int PAGE_SIZE = 100;
    // Same permissions as GET /sales/finished-goods.
    private static final String[] FINISHED_READ = {
            "sales:read_write", "sales:read", "inventory:read", "quality:read", "quality:read_write"
    };
    public static final String TOTALS = "inboundWeightByUnit";

    enum Scope { ALL, RAW, FINISHED }

    private final MaterialBatchService materials;
    private final FinishedGoodsBatchRepository finishedGoods;
    private final ToolRbacGuard permissions;
    private final BusinessRowScope rowScope;

    public static boolean matches(String input) {
        return scope(input).isPresent();
    }

    static Optional<Scope> scope(String input) {
        if (input == null) return Optional.empty();
        var match = QUESTION.matcher(input.strip());
        if (!match.matches()) return Optional.empty();
        String kind = match.group("kind");
        return Optional.of(kind == null ? Scope.ALL : "成品".equals(kind) ? Scope.FINISHED : Scope.RAW);
    }

    @Transactional(readOnly = true, isolation = Isolation.REPEATABLE_READ)
    public Map<String, Object> query(String factoryId, String input, Scope scope, Map<String, Object> context) {
        var actor = AuthenticatedActor.fromCurrentExecution()
                .filter(a -> a.hasFactoryBypass() || factoryId.equals(a.factoryId()))
                .orElseThrow(() -> new BusinessException(403, "缺少已认证的工厂数据访问身份。"));
        boolean canReadFinished = scope != Scope.RAW && permissions.hasAnyPermission(context, FINISHED_READ);
        if (scope == Scope.FINISHED && !canReadFinished) {
            throw new BusinessException(403, "当前账号没有读取成品入库明细的权限。");
        }
        DateRange range;
        try {
            range = TimeRangeFilter.orderRangeFromSentence(input, LocalDate.now());
        } catch (DateTimeParseException invalid) {
            throw new BusinessException(400, "入库日期无效，请提供有效的日期或起止日期。");
        }
        if (range == null || range.getStartDate().isAfter(range.getEndDate())) {
            throw new BusinessException(400, "请提供有效的入库起止日期。");
        }
        LocalDate from = range.getStartDate();
        LocalDate to = range.getEndDate();
        var groups = new LinkedHashMap<String, Object>();
        var lines = new ArrayList<String>();
        if (scope != Scope.FINISHED) {
            var raw = new WeightTotal();
            addMaterials(factoryId, from, to, raw);
            groups.put("rawMaterials", raw.data(false));
            lines.add("原料入库：" + raw.message());
        }
        if (scope != Scope.RAW) {
            if (canReadFinished) {
                var finished = new WeightTotal();
                var creators = rowScope.creatorIdsForExecution(factoryId, actor.id(), actor.role());
                addFinished(factoryId, creators, from, to, finished);
                boolean restricted = creators != null;
                groups.put("finishedGoods", finished.data(restricted));
                lines.add("成品入库：" + finished.message() + (restricted ? "仅含你有权查看的批次。" : ""));
            } else {
                groups.put("finishedGoods", Map.of("status", "PERMISSION_DENIED"));
                lines.add("成品入库：当前账号没有权限。");
            }
        }
        String message = from + " 至 " + to + "，入库重量：\n" + String.join("\n", lines);
        return Map.of("message", message, TOTALS, groups,
                TimeRangeFilter.APPLIED, Map.of("from", from.toString(), "to", to.toString()));
    }

    private void addMaterials(String factoryId, LocalDate from, LocalDate to, WeightTotal total) {
        var filter = new MaterialBatchListFilter(null, from, to);
        for (int number = 1; ; number++) {
            var request = new PageRequest();
            request.setPage(number);
            request.setSize(PAGE_SIZE);
            request.setSortBy("id");
            var page = materials.getMaterialBatchList(factoryId, request, filter);
            page.getContent().forEach(batch -> total.add(batch.getReceiptQuantity(), batch.getQuantityUnit()));
            if (number >= page.getTotalPages()) return;
        }
    }

    private void addFinished(String factoryId, List<Long> creators, LocalDate from, LocalDate to, WeightTotal total) {
        if (creators != null && creators.isEmpty()) return;
        // createdAt is when the finished batch was stocked; productionDate is the manufacturing date.
        var request = org.springframework.data.domain.PageRequest.of(0, PAGE_SIZE, Sort.by("id"));
        while (true) {
            var page = creators == null
                    ? finishedGoods.findByFactoryIdOrderByCreatedAtDesc(factoryId, request)
                    : finishedGoods.findByFactoryIdAndCreatedByInOrderByCreatedAtDesc(factoryId, creators, request);
            for (FinishedGoodsBatch batch : page) {
                LocalDate received = batch.getCreatedAt().toLocalDate();
                if (received.isBefore(from)) return;
                if (!received.isAfter(to) && !"REVERSED".equals(batch.getStatus())) {
                    total.add(batch.getProducedQuantity(), batch.getUnit());
                }
            }
            if (!page.hasNext()) return;
            request = request.next();
        }
    }

    private static final class WeightTotal {
        private final Map<String, BigDecimal> byUnit = new TreeMap<>();
        private int records;
        private int unknown;

        private Map<String, Object> data(boolean restricted) {
            return Map.of("status", "SUCCESS", "weightByUnit", byUnit, "inboundBatchCount", records,
                    "unknownWeightBatchCount", unknown, "restrictedToVisibleRows", restricted);
        }

        private String message() {
            if (records == 0) return "没有入库批次。";
            String breakdown = byUnit.entrySet().stream()
                    .map(e -> e.getValue().stripTrailingZeros().toPlainString() + " " + e.getKey())
                    .collect(Collectors.joining("、"));
            String weight = breakdown.isEmpty() ? "没有可确认的重量。" : breakdown + "（按单位分别合计）。";
            return weight + (unknown == 0 ? "" : "另有 " + unknown + " 个批次无法确认重量，未计入合计。");
        }

        private void add(BigDecimal quantity, String unit) {
            records++;
            String weightUnit = switch (unit == null ? "" : unit.strip().toLowerCase(Locale.ROOT)) {
                case "kg", "千克", "公斤" -> "kg";
                case "g", "克" -> "g";
                case "mg", "毫克" -> "mg";
                case "t", "吨" -> "t";
                case "斤", "市斤" -> "斤";
                case "lb", "lbs", "磅" -> "lb";
                case "oz", "盎司" -> "oz";
                default -> null;
            };
            if (weightUnit == null || quantity == null) {
                unknown++;
            } else {
                byUnit.merge(weightUnit, quantity, BigDecimal::add);
            }
        }
    }
}
