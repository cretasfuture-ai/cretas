package com.cretas.aims.service.smartbi.impl;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import com.cretas.aims.client.PythonSmartBIClient;
import com.cretas.aims.dto.smartbi.ExcelParseResponse;
import com.cretas.aims.entity.importrecon.ImportReconRun;
import com.cretas.aims.entity.smartbi.postgres.SmartBiPgExcelUpload;
import com.cretas.aims.repository.smartbi.postgres.SmartBiDynamicDataRepository;
import com.cretas.aims.repository.smartbi.postgres.SmartBiPgExcelUploadRepository;
import com.cretas.aims.repository.smartbi.postgres.SmartBiPgFieldDefinitionRepository;
import com.cretas.aims.service.importrecon.ImportReconEnqueuer;
import com.cretas.aims.service.smartbi.DynamicDataPersistenceService.DynamicPersistenceResult;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.slf4j.LoggerFactory;
import org.springframework.transaction.support.TransactionSynchronization;
import org.springframework.transaction.support.TransactionSynchronizationManager;
import org.springframework.transaction.support.TransactionSynchronizationUtils;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatCode;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.atLeastOnce;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

/**
 * 上传真入口 persistDynamic / retryPersistDynamic 上的「导入后对账入队」钩子 (B468 S1)。
 *
 * <p>守三件事: ① 只在 smartbi 库<b>提交之后</b>入队 (提交前 / 回滚都不入队); ② 入队抛什么都不能让上传失败 (afterCommit
 * 里抛的异常会冒到调用方, 所以钩子自己必须兜住); ③ 上传没落成 (没有数据行) 时根本不注册。
 * 用 TransactionSynchronizationManager 手动模拟事务边界: 这是 Spring 事务同步的真实机制, 不是桩。
 */
class ImportReconPersistHookContractTest {

    private SmartBiPgExcelUploadRepository uploadRepo;
    private SmartBiDynamicDataRepository dataRepo;
    private SmartBiPgFieldDefinitionRepository fieldRepo;
    private ImportReconEnqueuer enqueuer;
    private DynamicDataPersistenceServiceImpl svc;

    @BeforeEach
    void setUp() {
        uploadRepo = mock(SmartBiPgExcelUploadRepository.class);
        dataRepo = mock(SmartBiDynamicDataRepository.class);
        fieldRepo = mock(SmartBiPgFieldDefinitionRepository.class);
        enqueuer = mock(ImportReconEnqueuer.class);
        svc = new DynamicDataPersistenceServiceImpl(uploadRepo, dataRepo, fieldRepo, mock(PythonSmartBIClient.class));
        svc.setImportReconEnqueuer(enqueuer);
        when(uploadRepo.save(any(SmartBiPgExcelUpload.class))).thenAnswer(inv -> {
            SmartBiPgExcelUpload u = inv.getArgument(0);
            if (u.getId() == null) u.setId(77L);
            return u;
        });
        when(fieldRepo.saveAll(anyList())).thenAnswer(inv -> inv.getArgument(0));
        TransactionSynchronizationManager.initSynchronization();
    }

    @AfterEach
    void tearDown() {
        TransactionSynchronizationManager.clear();
    }

    private static ExcelParseResponse oneRow() {
        ExcelParseResponse r = new ExcelParseResponse();
        Map<String, Object> row = new LinkedHashMap<>();
        row.put("编码", "TA001");
        row.put("箱数", 5);
        r.setPreviewData(List.of(row));
        r.setRowCount(1);
        return r;
    }

    @Test
    void theUploadIsQueuedOnlyAfterTheSmartbiTransactionCommits() {
        DynamicPersistenceResult r = svc.persistDynamic("F1", oneRow(), List.of(), "周生产表.xlsx");
        assertThat(r.isSuccess()).as("上传本身成功").isTrue();
        assertThat(r.getUploadId()).isEqualTo(77L);

        // 提交之前: 不入队 (这时上传还可能回滚)
        verifyNoInteractions(enqueuer);

        TransactionSynchronizationUtils.triggerAfterCommit();

        verify(enqueuer).enqueue("F1", 77L, ImportReconRun.Trigger.UPLOAD);
    }

    @Test
    void aRolledBackUploadIsNeverQueued() {
        DynamicPersistenceResult r = svc.persistDynamic("F1", oneRow(), List.of(), "周生产表.xlsx");
        assertThat(r.isSuccess()).isTrue();

        // 事务回滚: 只有 afterCompletion(ROLLED_BACK), 没有 afterCommit
        TransactionSynchronizationUtils.triggerAfterCompletion(TransactionSynchronization.STATUS_ROLLED_BACK);

        verify(enqueuer, never()).enqueue(any(), any(), any());
    }

    @Test
    void aFailureWhileQueuingNeverBreaksTheUploadOrTheCommit() {
        doThrow(new RuntimeException("insert failed, 客户单价 28.53")).when(enqueuer).enqueue(any(), any(), any());
        Logger log = (Logger) LoggerFactory.getLogger(DynamicDataPersistenceServiceImpl.class);
        ListAppender<ILoggingEvent> app = new ListAppender<>();
        app.start();
        log.addAppender(app);
        try {
            DynamicPersistenceResult r = svc.persistDynamic("F1", oneRow(), List.of(), "周生产表.xlsx");
            assertThat(r.isSuccess()).isTrue();

            // afterCommit 里的异常会冒给调用方 ⇒ 钩子必须自己兜住
            assertThatCode(TransactionSynchronizationUtils::triggerAfterCommit).doesNotThrowAnyException();
        } finally {
            log.detachAppender(app);
        }
        verify(enqueuer).enqueue("F1", 77L, ImportReconRun.Trigger.UPLOAD);
        // 异常原文可能带业务数据: 日志里只有类名
        assertThat(app.list).extracting(ILoggingEvent::getFormattedMessage)
                .anyMatch(m -> m.contains("java.lang.RuntimeException")).noneMatch(m -> m.contains("28.53"));
    }

    @Test
    void theParsedRegionIsKeptSoThatTwoRegionsOfOneSheetAreNotTakenForAReUpload() {
        ExcelParseResponse region = oneRow();
        region.setSourceRegion("12-20");
        svc.persistDynamic("F1", region, List.of(), "周生产表.xlsx");
        svc.persistDynamic("F1", oneRow(), List.of(), "周生产表.xlsx");

        ArgumentCaptor<SmartBiPgExcelUpload> saved = ArgumentCaptor.forClass(SmartBiPgExcelUpload.class);
        verify(uploadRepo, atLeastOnce()).save(saved.capture());
        assertThat(saved.getAllValues()).anyMatch(u -> u.getContextInfo() != null
                && "12-20".equals(u.getContextInfo().get("sourceRegion")));
        assertThat(saved.getAllValues()).anyMatch(u -> u.getContextInfo() == null
                || !u.getContextInfo().containsKey("sourceRegion"));
    }

    @Test
    void anUploadWithNoDataRowsRegistersNothing() {
        ExcelParseResponse empty = new ExcelParseResponse();
        empty.setPreviewData(List.of());
        DynamicPersistenceResult r = svc.persistDynamic("F1", empty, List.of(), "空表.xlsx");
        assertThat(r.isSuccess()).isFalse();

        TransactionSynchronizationUtils.triggerAfterCommit();

        verifyNoInteractions(enqueuer);
    }

    @Test
    void retryingAnUploadQueuesItAfterCommitWithTheRetryTrigger() {
        SmartBiPgExcelUpload existing = new SmartBiPgExcelUpload();
        existing.setId(88L);
        existing.setFactoryId("F1");
        when(uploadRepo.findById(88L)).thenReturn(Optional.of(existing));

        DynamicPersistenceResult r = svc.retryPersistDynamic(88L, "F1", oneRow(), "周生产表.xlsx");
        assertThat(r.isSuccess()).isTrue();
        verifyNoInteractions(enqueuer);

        TransactionSynchronizationUtils.triggerAfterCommit();

        verify(enqueuer).enqueue(eq("F1"), eq(88L), eq(ImportReconRun.Trigger.RETRY));
    }

    @Test
    void withoutAQueueBeanTheUploadStillWorks() {
        svc.setImportReconEnqueuer(null);
        DynamicPersistenceResult r = svc.persistDynamic("F1", oneRow(), List.of(), "周生产表.xlsx");
        assertThat(r.isSuccess()).isTrue();
        assertThatCode(TransactionSynchronizationUtils::triggerAfterCommit).doesNotThrowAnyException();
    }
}
