package com.cretas.aims.service.demo;

import org.springframework.http.server.PathContainer;
import org.springframework.http.server.PathContainer.PathSegment;
import org.springframework.web.util.pattern.PathPattern;
import org.springframework.web.util.pattern.PathPatternParser;

import java.util.Arrays;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.stream.Collectors;

/** Exact controller routes whose requested operation requires a service absent from the sandbox. */
final class DemoSandboxUnavailableRoutes {

    private static final Map<String, List<PathPattern>> ROUTES = Map.of(
            "GET", routes(
                    "/smart-bi/dashboard/executive/insights",
                    "/smart-bi/dashboard/executive/insights/custom",
                    "/smart-bi/dashboard/executive/insights/custom/stream",
                    "/food-kb/feedback/stats",
                    "/vision-training/templates",
                    "/vision-training/recipes",
                    "/vision-training/drafts",
                    "/vision-training/drafts/{projectId}",
                    "/vision-training/drafts/{projectId}/plan",
                    "/vision-training/drafts/{projectId}/jobs",
                    "/vision-training/drafts/{projectId}/preparation"),
            "POST", routes(
                    "/smart-bi/factory-analysis",
                    "/smart-bi/generate-adaptive-charts",
                    "/smart-bi/generate-chart",
                    "/smart-bi/upload",
                    "/smart-bi/upload-and-analyze",
                    "/smart-bi/upload-batch",
                    "/smart-bi/upload-batch-stream",
                    "/smart-bi/retry-sheet/{uploadId}",
                    "/ai/analysis/cost/batch",
                    "/ai/analysis/cost/time-range",
                    "/ai/analysis/cost/time-range/stream",
                    "/ai/analysis/cost/compare",
                    "/ai/analysis/employee/{employeeId}",
                    "/ai/analysis/employee/{employeeId}/followup",
                    "/ai/reports/generate",
                    "/conversation/start",
                    "/conversation/start/stream",
                    "/conversation/{sessionId}/reply",
                    "/conversation/{sessionId}/reply/stream",
                    "/food-kb/feedback/submit",
                    "/food-kb/feedback/log-query",
                    "/form-assistant/parse/stream",
                    "/form-assistant/ocr",
                    "/form-assistant/generate-schema",
                    "/form-assistant/validation-feedback",
                    "/ai-rules/parse-rule",
                    "/ai-rules/parse-and-save-rule",
                    "/ai-rules/parse-state-machine",
                    "/ai-rules/parse-and-save-state-machine",
                    "/ai-config/language/recognize",
                    "/ai-config/trade-calibers/recognize",
                    "/warehouse/layout/recognize",
                    "/label-qc/capture-quality",
                    "/label-qc/tasks/{taskId}/submit",
                    "/label-qc/tasks/{taskId}/retry",
                    "/vision-training/preview",
                    "/vision-training/drafts",
                    "/vision-training/drafts/{projectId}/jobs",
                    "/vision-training/drafts/{projectId}/preparation/{operation:photos|image|review|standard|submit|export}"));

    private DemoSandboxUnavailableRoutes() {}

    static boolean matches(String method, String validatedTargetPath) {
        String verb = method == null || method.isBlank() ? "GET" : method.toUpperCase(Locale.ROOT);
        List<PathPattern> routes = ROUTES.get("HEAD".equals(verb) ? "GET" : verb);
        if (routes == null) return false;
        // Match the controller path without matrix parameters, repeated separators or dot segments.
        // The gateway rejects encoded paths before this check and forwards ordinary paths verbatim.
        String normalized = PathContainer.parsePath(validatedTargetPath).elements().stream()
                .filter(PathSegment.class::isInstance)
                .map(PathSegment.class::cast)
                .map(PathSegment::valueToMatch)
                .filter(segment -> !segment.isEmpty() && !".".equals(segment))
                .collect(Collectors.joining("/", "/", ""));
        PathContainer path = PathContainer.parsePath(normalized);
        return routes.stream().anyMatch(route -> route.matches(path));
    }

    private static List<PathPattern> routes(String... templates) {
        return Arrays.stream(templates)
                .map(route -> PathPatternParser.defaultInstance.parse("/api/mobile/F006" + route))
                .toList();
    }
}
