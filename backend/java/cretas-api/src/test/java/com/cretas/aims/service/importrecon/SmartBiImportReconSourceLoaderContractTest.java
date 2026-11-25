package com.cretas.aims.service.importrecon;

import com.cretas.aims.entity.smartbi.enums.UploadStatus;
import com.cretas.aims.entity.smartbi.postgres.SmartBiDynamicData;
import com.cretas.aims.repository.smartbi.postgres.SmartBiDynamicDataRepository;
import com.cretas.aims.repository.smartbi.postgres.SmartBiPgExcelUploadRepository;
import jakarta.persistence.EntityManager;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.data.domain.PageRequest;
import org.springframework.data.domain.Pageable;
import org.springframework.data.domain.SliceImpl;

import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Collection;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoMoreInteractions;
import static org.mockito.Mockito.when;

/**
 * 对账读来源的租户边界与内存边界 (B468 S1): 只读本厂的上传和行; 一页一页读、读完一页清一页; 读够就停。
 */
class SmartBiImportReconSourceLoaderContractTest {

    private final SmartBiPgExcelUploadRepository uploads = mock(SmartBiPgExcelUploadRepository.class);
    private final SmartBiDynamicDataRepository data = mock(SmartBiDynamicDataRepository.class);
    private final EntityManager em = mock(EntityManager.class);
    private final SmartBiImportReconSourceLoader loader = new SmartBiImportReconSourceLoader(uploads, data);

    @BeforeEach
    void setUp() {
        loader.setEntityManager(em);
    }

    private static SmartBiDynamicData row(int idx) {
        SmartBiDynamicData d = new SmartBiDynamicData();
        d.setRowIndex(idx);
        d.setRowData(Map.of("编码", "TA001"));
        return d;
    }

    @Test
    void anotherFactorysUploadLeakedByTheRepositoryNeverEntersTheComparison() {
        when(uploads.findReconHeads(eq("F1"), any(), anyInt())).thenReturn(List.of(
                new Object[]{1L, "a.xlsx", "Sheet1", 3, null, "F1"},
                new Object[]{2L, "b.xlsx", "Sheet1", 3, null, "OTHER"},
                new Object[]{3L, null, null, null, "0-9", "F1"}));

        assertThat(loader.heads("F1", LocalDateTime.now(), 10)).containsExactly(
                new ImportReconEngine.Head(1, "a.xlsx", "Sheet1", 3, null),
                new ImportReconEngine.Head(3, null, null, 0, "0-9"));
    }

    @Test
    void rowsAreReadPageByPageWithTheCallersFactoryIdAndEachPageIsReleased() {
        when(data.findSliceByFactoryIdAndUploadIdOrderByRowIndex(eq("F1"), eq(1L), any(Pageable.class)))
                .thenAnswer(inv -> {
                    Pageable p = inv.getArgument(2);
                    return new SliceImpl<>(List.of(row(p.getPageNumber())), p, p.getPageNumber() < 2);
                });
        List<Integer> seen = new ArrayList<>();

        loader.readRows("F1", 1L, page -> {
            page.forEach(r -> seen.add(r.index()));
            return true;
        });

        assertThat(seen).containsExactly(0, 1, 2);
        verify(em, times(3)).clear();
        for (int i = 0; i < 3; i++) {
            verify(data).findSliceByFactoryIdAndUploadIdOrderByRowIndex("F1", 1L,
                    PageRequest.of(i, SmartBiImportReconSourceLoader.PAGE));
        }
        verifyNoMoreInteractions(data);
    }

    @Test
    void readingStopsAsSoonAsTheSinkHasEnough() {
        when(data.findSliceByFactoryIdAndUploadIdOrderByRowIndex(eq("F1"), eq(1L), any(Pageable.class)))
                .thenAnswer(inv -> new SliceImpl<>(List.of(row(0)), inv.getArgument(2), true));

        loader.readRows("F1", 1L, page -> false);

        verify(data, times(1)).findSliceByFactoryIdAndUploadIdOrderByRowIndex(any(), any(), any());
    }

    @Test
    void theHeaderSampleIsBoundedAndScopedToTheFactory() {
        when(data.findSliceByFactoryIdAndUploadIdOrderByRowIndex("F1", 1L, PageRequest.of(0, 20)))
                .thenReturn(new SliceImpl<>(List.of(row(0))));
        assertThat(loader.sample("F1", 1L, 20)).hasSize(1);
        verify(data).findSliceByFactoryIdAndUploadIdOrderByRowIndex("F1", 1L, PageRequest.of(0, 20));
        verifyNoMoreInteractions(data);
    }

    @Test
    void anUnfinishedUploadIsOnlyLookedForAmongFilesOfTheSameNameInTheSameFactory() {
        LocalDateTime after = LocalDateTime.now().minusMinutes(30);
        when(uploads.findFileNames("F1", List.of(1L))).thenReturn(List.of("周表.xlsx"));
        when(uploads.existsByFactoryIdAndUploadStatusInAndUpdatedAtAfterAndFileNameIn(
                eq("F1"), any(), eq(after), eq(List.of("周表.xlsx")))).thenReturn(true);

        assertThat(loader.hasInFlight("F1", List.of(1L), after)).isTrue();
        assertThat(loader.hasInFlight("F1", List.of(2L), after)).as("查不到文件名 ⇒ 不等").isFalse();

        @SuppressWarnings("unchecked")
        ArgumentCaptor<Collection<UploadStatus>> st = ArgumentCaptor.forClass(Collection.class);
        verify(uploads).existsByFactoryIdAndUploadStatusInAndUpdatedAtAfterAndFileNameIn(eq("F1"), st.capture(), any(), any());
        assertThat(st.getValue()).contains(UploadStatus.PARSING, UploadStatus.RETRYING)
                .doesNotContain(UploadStatus.COMPLETED, UploadStatus.FAILED);
        verify(uploads, never()).existsByFactoryIdAndUploadStatusInAndUpdatedAtAfter(any(), any(), any());
    }

    @Test
    void aManualRunWaitsForAnyUnfinishedUploadOfTheFactory() {
        LocalDateTime after = LocalDateTime.now().minusMinutes(30);
        when(uploads.existsByFactoryIdAndUploadStatusInAndUpdatedAtAfter(eq("F1"), any(), eq(after))).thenReturn(true);
        assertThat(loader.hasInFlight("F1", List.of(), after)).isTrue();
        assertThat(loader.hasInFlight("F2", List.of(), after)).isFalse();
    }
}
