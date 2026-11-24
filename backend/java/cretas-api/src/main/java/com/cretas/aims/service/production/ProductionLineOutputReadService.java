package com.cretas.aims.service.production;

import com.cretas.aims.repository.ProductionBatchRepository;
import com.cretas.aims.repository.ProductionBatchRepository.LineOutput;
import com.cretas.aims.service.processsecret.ProcessSecretAggregateExclusions;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDate;
import java.util.List;

@Service
@RequiredArgsConstructor
public class ProductionLineOutputReadService {
    private final ProductionBatchRepository batches;
    private final ProcessSecretAggregateExclusions exclusions;

    @Transactional(readOnly = true)
    public List<LineOutput> rankCompletedOutput(String factoryId, LocalDate start, LocalDate end) {
        var scope = exclusions.forCurrentCaller(factoryId, "production_line_output_rank");
        return batches.rankCompletedLineOutput(factoryId, start.atStartOfDay(), end.plusDays(1).atStartOfDay(),
                scope.productTypeIdsOrSentinel(), scope.planIdsOrSentinel());
    }
}
