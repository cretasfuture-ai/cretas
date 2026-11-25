package com.cretas.aims.service.importrecon;

import com.cretas.aims.entity.smartbi.enums.UploadStatus;
import com.cretas.aims.entity.smartbi.postgres.SmartBiDynamicData;
import com.cretas.aims.entity.smartbi.postgres.SmartBiPgExcelUpload;
import com.cretas.aims.repository.smartbi.postgres.SmartBiDynamicDataRepository;
import com.cretas.aims.repository.smartbi.postgres.SmartBiPgExcelUploadRepository;
import lombok.RequiredArgsConstructor;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.data.domain.Page;
import org.springframework.data.domain.PageRequest;
import org.springframework.stereotype.Component;
import org.springframework.transaction.annotation.Transactional;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** 从 smartbi 库读来源表: 只读事务, 只取本厂 COMPLETED 的上传, 行数据按本厂 + uploadId 分页取。 */
@Component
@RequiredArgsConstructor
@ConditionalOnProperty(name = "smartbi.postgres.enabled", havingValue = "true", matchIfMissing = false)
public class SmartBiImportReconSourceLoader implements ImportReconSourceLoader {

    static final int PAGE = 5000;

    private final SmartBiPgExcelUploadRepository uploadRepository;
    private final SmartBiDynamicDataRepository dataRepository;

    @Override
    @Transactional(value = "smartbiPostgresTransactionManager", readOnly = true)
    public Loaded load(String factoryId) {
        List<SmartBiPgExcelUpload> uploads = new ArrayList<>(
                uploadRepository.findByFactoryIdAndUploadStatus(factoryId, UploadStatus.COMPLETED));
        // 双保险: 仓储按厂过滤, 这里再核对一次, 别厂的上传一张都不进来
        uploads.removeIf(u -> !factoryId.equals(u.getFactoryId()));
        uploads.sort(Comparator.comparing(SmartBiPgExcelUpload::getId).reversed());
        boolean truncated = uploads.size() > MAX_SHEETS;
        if (truncated) uploads = new ArrayList<>(uploads.subList(0, MAX_SHEETS));

        List<ImportReconEngine.SourceSheet> sheets = new ArrayList<>();
        Map<Long, Integer> skipped = new LinkedHashMap<>();
        for (SmartBiPgExcelUpload u : uploads) {
            int rc = u.getRowCount() == null ? 0 : u.getRowCount();
            if (rc > MAX_ROWS) {
                skipped.put(u.getId(), rc);
                continue;
            }
            List<ImportReconEngine.Row> rows = new ArrayList<>();
            int page = 0;
            while (true) {
                Page<SmartBiDynamicData> p = dataRepository.findByFactoryIdAndUploadIdOrderByRowIndex(
                        factoryId, u.getId(), PageRequest.of(page, PAGE));
                for (SmartBiDynamicData d : p.getContent()) {
                    if (d.getRowData() == null) continue;
                    rows.add(new ImportReconEngine.Row(d.getRowIndex() == null ? rows.size() : d.getRowIndex(), d.getRowData()));
                }
                if (!p.hasNext()) break;
                page++;
            }
            sheets.add(new ImportReconEngine.SourceSheet(u.getId(),
                    u.getFileName() == null ? "" : u.getFileName(),
                    u.getSheetName() == null ? "" : u.getSheetName(), rows));
        }
        return new Loaded(sheets, skipped, truncated);
    }
}
