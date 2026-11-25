package com.cretas.aims.service.importrecon;

import com.cretas.aims.entity.smartbi.enums.UploadStatus;
import com.cretas.aims.entity.smartbi.postgres.SmartBiDynamicData;
import com.cretas.aims.repository.smartbi.postgres.SmartBiDynamicDataRepository;
import com.cretas.aims.repository.smartbi.postgres.SmartBiPgExcelUploadRepository;
import jakarta.persistence.EntityManager;
import jakarta.persistence.PersistenceContext;
import lombok.RequiredArgsConstructor;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.data.domain.PageRequest;
import org.springframework.data.domain.Slice;
import org.springframework.stereotype.Component;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Collection;
import java.util.List;
import java.util.Set;
import java.util.function.Predicate;

/** 从 smartbi 库读来源表: 只读事务, 只取本厂 COMPLETED 的上传, 行数据按本厂 + uploadId 逐页流过。 */
@Component
@RequiredArgsConstructor
@ConditionalOnProperty(name = "smartbi.postgres.enabled", havingValue = "true", matchIfMissing = false)
public class SmartBiImportReconSourceLoader implements ImportReconSourceLoader {

    static final int PAGE = 2000;
    private static final Set<UploadStatus> IN_FLIGHT = Set.of(UploadStatus.PENDING, UploadStatus.PARSING,
            UploadStatus.PROCESSING, UploadStatus.RETRYING);

    private final SmartBiPgExcelUploadRepository uploadRepository;
    private final SmartBiDynamicDataRepository dataRepository;

    @PersistenceContext(unitName = "smartbiPostgres")
    private EntityManager entityManager;

    void setEntityManager(EntityManager em) {
        this.entityManager = em;
    }

    @Override
    @Transactional(value = "smartbiPostgresTransactionManager", readOnly = true)
    public List<ImportReconEngine.Head> heads(String factoryId, LocalDateTime since, int max) {
        List<ImportReconEngine.Head> out = new ArrayList<>();
        for (Object[] r : uploadRepository.findReconHeads(factoryId, since, max)) {
            // 双保险: 查询按厂过滤, 这里再核对一次, 别厂的上传一张都不进来
            if (!factoryId.equals(r[5])) continue;
            out.add(new ImportReconEngine.Head(((Number) r[0]).longValue(), (String) r[1], (String) r[2],
                    r[3] == null ? 0 : ((Number) r[3]).intValue(), (String) r[4]));
        }
        return out;
    }

    @Override
    @Transactional(value = "smartbiPostgresTransactionManager", readOnly = true)
    public List<ImportReconEngine.Row> sample(String factoryId, long uploadId, int rows) {
        return rowsOf(dataRepository.findSliceByFactoryIdAndUploadIdOrderByRowIndex(
                factoryId, uploadId, PageRequest.of(0, rows)));
    }

    @Override
    @Transactional(value = "smartbiPostgresTransactionManager", readOnly = true)
    public void readRows(String factoryId, long uploadId, Predicate<List<ImportReconEngine.Row>> sink) {
        int page = 0;
        while (true) {
            Slice<SmartBiDynamicData> s = dataRepository.findSliceByFactoryIdAndUploadIdOrderByRowIndex(
                    factoryId, uploadId, PageRequest.of(page++, PAGE));
            boolean more = sink.test(rowsOf(s)) && s.hasNext();
            entityManager.clear();
            if (!more) return;
        }
    }

    @Override
    @Transactional(value = "smartbiPostgresTransactionManager", readOnly = true)
    public boolean hasInFlight(String factoryId, Collection<Long> uploadIds, LocalDateTime updatedAfter) {
        if (uploadIds.isEmpty()) {
            return uploadRepository.existsByFactoryIdAndUploadStatusInAndUpdatedAtAfter(factoryId, IN_FLIGHT, updatedAfter);
        }
        List<String> names = uploadRepository.findFileNames(factoryId, uploadIds);
        return !names.isEmpty() && uploadRepository.existsByFactoryIdAndUploadStatusInAndUpdatedAtAfterAndFileNameIn(
                factoryId, IN_FLIGHT, updatedAfter, names);
    }

    private static List<ImportReconEngine.Row> rowsOf(Slice<SmartBiDynamicData> slice) {
        List<ImportReconEngine.Row> rows = new ArrayList<>();
        for (SmartBiDynamicData d : slice.getContent()) {
            if (d.getRowData() == null) continue;
            rows.add(new ImportReconEngine.Row(d.getRowIndex() == null ? rows.size() : d.getRowIndex(), d.getRowData()));
        }
        return rows;
    }
}
