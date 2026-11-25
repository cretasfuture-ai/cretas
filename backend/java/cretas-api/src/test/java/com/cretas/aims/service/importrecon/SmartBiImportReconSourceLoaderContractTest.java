package com.cretas.aims.service.importrecon;

import com.cretas.aims.entity.smartbi.enums.UploadStatus;
import com.cretas.aims.entity.smartbi.postgres.SmartBiDynamicData;
import com.cretas.aims.entity.smartbi.postgres.SmartBiPgExcelUpload;
import com.cretas.aims.repository.smartbi.postgres.SmartBiDynamicDataRepository;
import com.cretas.aims.repository.smartbi.postgres.SmartBiPgExcelUploadRepository;
import org.junit.jupiter.api.Test;
import org.springframework.data.domain.PageImpl;
import org.springframework.data.domain.Pageable;

import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * 对账读来源的租户边界 (B468 S1): 只读本厂的上传和行; 别厂上传即使被仓储漏出来也不能进对账; 超大上传跳过并如实记录。
 */
class SmartBiImportReconSourceLoaderContractTest {

    private final SmartBiPgExcelUploadRepository uploads = mock(SmartBiPgExcelUploadRepository.class);
    private final SmartBiDynamicDataRepository data = mock(SmartBiDynamicDataRepository.class);
    private final SmartBiImportReconSourceLoader loader = new SmartBiImportReconSourceLoader(uploads, data);

    private static SmartBiPgExcelUpload upload(long id, String factory, String file, int rows) {
        SmartBiPgExcelUpload u = new SmartBiPgExcelUpload();
        u.setId(id);
        u.setFactoryId(factory);
        u.setFileName(file);
        u.setSheetName("Sheet1");
        u.setRowCount(rows);
        return u;
    }

    private static SmartBiDynamicData row(int idx) {
        SmartBiDynamicData d = new SmartBiDynamicData();
        d.setRowIndex(idx);
        d.setRowData(Map.of("编码", "TA001"));
        return d;
    }

    @Test
    void anotherFactorysUploadLeakedByTheRepositoryNeverEntersTheComparison() {
        when(uploads.findByFactoryIdAndUploadStatus("F1", UploadStatus.COMPLETED))
                .thenReturn(List.of(upload(1, "F1", "a.xlsx", 1), upload(2, "OTHER", "b.xlsx", 1)));
        when(data.findByFactoryIdAndUploadIdOrderByRowIndex(eq("F1"), eq(1L), any(Pageable.class)))
                .thenReturn(new PageImpl<>(List.of(row(0))));

        ImportReconSourceLoader.Loaded loaded = loader.load("F1");

        assertThat(loaded.sheets()).extracting(ImportReconEngine.SourceSheet::fileName).containsExactly("a.xlsx");
        verify(data, never()).findByFactoryIdAndUploadIdOrderByRowIndex(eq("OTHER"), anyLong(), any(Pageable.class));
        verify(data, never()).findByFactoryIdAndUploadIdOrderByRowIndex(any(), eq(2L), any(Pageable.class));
    }

    @Test
    void rowsAreAlwaysReadWithTheCallersFactoryId() {
        when(uploads.findByFactoryIdAndUploadStatus("F1", UploadStatus.COMPLETED))
                .thenReturn(List.of(upload(1, "F1", "a.xlsx", 1)));
        when(data.findByFactoryIdAndUploadIdOrderByRowIndex(eq("F1"), eq(1L), any(Pageable.class)))
                .thenReturn(new PageImpl<>(List.of(row(0))));

        ImportReconSourceLoader.Loaded loaded = loader.load("F1");

        assertThat(loaded.sheets()).hasSize(1);
        assertThat(loaded.sheets().get(0).rows()).hasSize(1);
        verify(data).findByFactoryIdAndUploadIdOrderByRowIndex(eq("F1"), eq(1L), any(Pageable.class));
    }

    @Test
    void anOversizedUploadIsSkippedAndReportedNotSilentlyDropped() {
        when(uploads.findByFactoryIdAndUploadStatus("F1", UploadStatus.COMPLETED))
                .thenReturn(List.of(upload(9, "F1", "huge.xlsx", ImportReconSourceLoader.MAX_ROWS + 1)));

        ImportReconSourceLoader.Loaded loaded = loader.load("F1");

        assertThat(loaded.sheets()).isEmpty();
        assertThat(loaded.skippedLarge()).containsKey(9L);
        verify(data, never()).findByFactoryIdAndUploadIdOrderByRowIndex(any(), anyLong(), any(Pageable.class));
    }
}
