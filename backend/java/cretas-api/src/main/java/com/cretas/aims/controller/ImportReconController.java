package com.cretas.aims.controller;

import com.cretas.aims.annotation.RequirePermission;
import com.cretas.aims.dto.common.ApiResponse;
import com.cretas.aims.entity.importrecon.ImportReconDiff;
import com.cretas.aims.entity.importrecon.ImportReconRun;
import com.cretas.aims.entity.importrecon.ImportReconSourceProfile;
import com.cretas.aims.exception.BusinessException;
import com.cretas.aims.service.importrecon.ImportReconProfileService;
import com.cretas.aims.service.importrecon.ImportReconService;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.tags.Tag;
import jakarta.servlet.http.HttpServletRequest;
import lombok.RequiredArgsConstructor;
import org.springframework.format.annotation.DateTimeFormat;
import org.springframework.web.bind.annotation.*;

import java.time.LocalDate;
import java.util.List;

/**
 * 文件导入后对账 (B468 S1): 运行记录 / 差异 / 汇总 / 手动跑。只读展示 + 触发一次对账, ⛔ 不改批次、不改文件。
 * 处置 (关闭 / 转待办) 走 /issues/dispositions, 来源类型 IMPORT_RECON_DIFF。
 *
 * <p>读权限 = 生产 / 质检 / 财务读; 手动跑 = 生产 / 质检写; 改来源配置 = 工厂配置写 (与工厂设置同一权限)。
 * 别厂的差异 id / 上传 id 一律 404。
 */
@RestController
@RequiredArgsConstructor
@RequestMapping("/api/mobile/{factoryId}/import-recon")
@Tag(name = "导入对账", description = "文件导入后两份来源对不上的差异")
public class ImportReconController {

    private final ImportReconService service;
    private final ImportReconProfileService profileService;

    public record TriggerRequest(LocalDate dateFrom, LocalDate dateTo) {
    }

    public record TriggerResult(String runId) {
    }

    @RequirePermission({"production:read", "production:read_write", "quality:read", "quality:read_write",
            "finance:read", "finance:read_write"})
    @GetMapping("/runs")
    @Operation(summary = "对账运行记录", description = "最近 30 次, 含「没核」及原因")
    public ApiResponse<List<ImportReconRun>> listRuns(@PathVariable String factoryId, HttpServletRequest http) {
        ShortageCaseActionController.actor(http, factoryId);
        return ApiResponse.success("获取成功", service.recentRuns(factoryId));
    }

    @RequirePermission({"production:read", "production:read_write", "quality:read", "quality:read_write",
            "finance:read", "finance:read_write"})
    @GetMapping("/diffs")
    @Operation(summary = "对账差异列表", description = "默认只看未关闭 (OPEN); 日期 / 产品可选")
    public ApiResponse<List<ImportReconDiff>> listDiffs(
            @PathVariable String factoryId,
            @RequestParam(required = false) String state,
            @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) LocalDate from,
            @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) LocalDate to,
            @RequestParam(required = false) String productCode,
            HttpServletRequest http) {
        ShortageCaseActionController.actor(http, factoryId);
        return ApiResponse.success("获取成功", service.listDiffs(factoryId, parseState(state), from, to, productCode));
    }

    @RequirePermission({"production:read", "production:read_write", "quality:read", "quality:read_write",
            "finance:read", "finance:read_write"})
    @GetMapping("/diffs/{diffId}")
    @Operation(summary = "单条差异详情", description = "别厂的 id 返回 404")
    public ApiResponse<ImportReconDiff> getDiff(@PathVariable String factoryId, @PathVariable String diffId,
                                                HttpServletRequest http) {
        ShortageCaseActionController.actor(http, factoryId);
        return ApiResponse.success("获取成功", service.getDiff(factoryId, diffId));
    }

    @RequirePermission({"production:read", "production:read_write", "quality:read", "quality:read_write",
            "finance:read", "finance:read_write"})
    @GetMapping("/summary")
    @Operation(summary = "对账汇总", description = "期内未关闭的差异数、按单位的净差、前 3 条")
    public ApiResponse<ImportReconService.Summary> summary(
            @PathVariable String factoryId,
            @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) LocalDate from,
            @RequestParam(required = false) @DateTimeFormat(iso = DateTimeFormat.ISO.DATE) LocalDate to,
            @RequestParam(required = false) String productCode,
            HttpServletRequest http) {
        ShortageCaseActionController.actor(http, factoryId);
        return ApiResponse.success("获取成功", service.summary(factoryId, from, to, productCode));
    }

    @RequirePermission({"production:read_write", "quality:read_write"})
    @PostMapping("/runs")
    @Operation(summary = "手动跑一次对账", description = "本厂全部来源互比, 可限日期窗口; 已有待执行的并成一条")
    public ApiResponse<TriggerResult> triggerRun(@PathVariable String factoryId,
                                                 @RequestBody(required = false) TriggerRequest body,
                                                 HttpServletRequest http) {
        ShortageCaseActionController.actor(http, factoryId);
        LocalDate from = body == null ? null : body.dateFrom();
        LocalDate to = body == null ? null : body.dateTo();
        return ApiResponse.success("已排队, 稍后在运行记录里看结果", new TriggerResult(service.triggerManual(factoryId, from, to)));
    }

    @RequirePermission({"production:read", "production:read_write", "quality:read", "quality:read_write",
            "finance:read", "finance:read_write"})
    @GetMapping("/profiles")
    @Operation(summary = "对账来源配置", description = "本厂配置了哪几种表头要互相核")
    public ApiResponse<List<ImportReconSourceProfile>> listProfiles(@PathVariable String factoryId,
                                                                   HttpServletRequest http) {
        ShortageCaseActionController.actor(http, factoryId);
        return ApiResponse.success("获取成功", profileService.list(factoryId));
    }

    @RequirePermission("system:read_write")
    @PutMapping("/profiles")
    @Operation(summary = "保存一种来源配置", description = "按本厂一次上传的表头; 同一种表头再存是修改")
    public ApiResponse<ImportReconSourceProfile> saveProfile(@PathVariable String factoryId,
                                                             @RequestBody ImportReconProfileService.SaveRequest body,
                                                             HttpServletRequest http) {
        ShortageCaseActionController.actor(http, factoryId);
        return ApiResponse.success("已保存", profileService.save(factoryId, body));
    }

    private static ImportReconDiff.State parseState(String state) {
        if (state == null || state.isBlank()) return null;
        try {
            return ImportReconDiff.State.valueOf(state.trim());
        } catch (IllegalArgumentException e) {
            throw new BusinessException(400, "状态只能是 OPEN / AUTO_CLOSED / SOURCE_REMOVED");
        }
    }
}
