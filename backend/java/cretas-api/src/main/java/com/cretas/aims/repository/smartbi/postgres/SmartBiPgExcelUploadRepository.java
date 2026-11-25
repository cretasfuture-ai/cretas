package com.cretas.aims.repository.smartbi.postgres;

import com.cretas.aims.dto.smartbi.UploadHistoryDTO;
import com.cretas.aims.entity.smartbi.enums.UploadStatus;
import com.cretas.aims.entity.smartbi.postgres.SmartBiPgExcelUpload;
import org.springframework.data.domain.Page;
import org.springframework.data.domain.Pageable;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Modifying;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;
import org.springframework.stereotype.Repository;

import java.time.LocalDateTime;
import java.util.List;
import java.util.Optional;

/**
 * SmartBI PostgreSQL Excel Upload Repository
 *
 * @author Cretas Team
 * @version 1.0.0
 * @since 2026-01-25
 */
@Repository
public interface SmartBiPgExcelUploadRepository extends JpaRepository<SmartBiPgExcelUpload, Long> {

    /**
     * Find all uploads for a factory
     */
    List<SmartBiPgExcelUpload> findByFactoryIdOrderByCreatedAtDesc(String factoryId);

    /**
     * Find uploads for a factory with pagination
     */
    Page<SmartBiPgExcelUpload> findByFactoryIdOrderByCreatedAtDesc(String factoryId, Pageable pageable);

    /**
     * Lightweight projection query — skips large JSONB columns (detectedStructure, fieldMappings, contextInfo).
     * Use this for listing endpoints to avoid loading 250KB+ per record.
     */
    @Query("SELECT new com.cretas.aims.dto.smartbi.UploadHistoryDTO(" +
           "u.id, u.fileName, u.sheetName, u.detectedTableType, " +
           "u.rowCount, u.columnCount, u.uploadStatus, u.createdAt) " +
           "FROM SmartBiPgExcelUpload u WHERE u.factoryId = :factoryId " +
           "ORDER BY u.createdAt DESC")
    Page<UploadHistoryDTO> findUploadHistoryLightweight(
            @Param("factoryId") String factoryId, Pageable pageable);

    /**
     * Find uploads by factory and status
     */
    List<SmartBiPgExcelUpload> findByFactoryIdAndUploadStatus(
            String factoryId, UploadStatus uploadStatus);

    /**
     * Find uploads by table type
     */
    List<SmartBiPgExcelUpload> findByFactoryIdAndDetectedTableType(
            String factoryId, String detectedTableType);

    /**
     * Find latest upload for a factory
     */
    Optional<SmartBiPgExcelUpload> findFirstByFactoryIdOrderByCreatedAtDesc(String factoryId);

    /**
     * Find by factory and file name
     */
    Optional<SmartBiPgExcelUpload> findByFactoryIdAndFileName(String factoryId, String fileName);

    /**
     * B468 导入对账: 本厂已完成的上传头 [id, file_name, sheet_name, row_count, 区域, factory_id], 新的在前。
     * 不取 JSONB 大列 (只取 context_info 里的区域文字)。
     */
    @Query(nativeQuery = true, value = "SELECT u.id, u.file_name, u.sheet_name, u.row_count, "
            + "u.context_info ->> 'sourceRegion', u.factory_id FROM smart_bi_pg_excel_uploads u "
            + "WHERE u.factory_id = :factoryId AND u.upload_status = 'COMPLETED' "
            + "AND COALESCE(u.updated_at, u.created_at) >= :since ORDER BY u.id DESC LIMIT :max")
    List<Object[]> findReconHeads(@Param("factoryId") String factoryId, @Param("since") LocalDateTime since,
                                  @Param("max") int max);

    @Query("SELECT DISTINCT u.fileName FROM SmartBiPgExcelUpload u WHERE u.factoryId = :factoryId AND u.id IN :ids "
            + "AND u.fileName IS NOT NULL")
    List<String> findFileNames(@Param("factoryId") String factoryId, @Param("ids") java.util.Collection<Long> ids);

    boolean existsByFactoryIdAndUploadStatusInAndUpdatedAtAfter(
            String factoryId, java.util.Collection<UploadStatus> statuses, LocalDateTime after);

    boolean existsByFactoryIdAndUploadStatusInAndUpdatedAtAfterAndFileNameIn(
            String factoryId, java.util.Collection<UploadStatus> statuses, LocalDateTime after,
            java.util.Collection<String> fileNames);

    /**
     * Update upload status
     */
    @Modifying
    @Query("UPDATE SmartBiPgExcelUpload u SET u.uploadStatus = :status, u.updatedAt = :now WHERE u.id = :id")
    void updateStatus(
            @Param("id") Long id,
            @Param("status") UploadStatus status,
            @Param("now") LocalDateTime now);

    /**
     * Update upload status with error message
     */
    @Modifying
    @Query("UPDATE SmartBiPgExcelUpload u SET u.uploadStatus = :status, u.errorMessage = :error, u.updatedAt = :now WHERE u.id = :id")
    void updateStatusWithError(
            @Param("id") Long id,
            @Param("status") UploadStatus status,
            @Param("error") String error,
            @Param("now") LocalDateTime now);

    /**
     * Count uploads by factory and status
     */
    long countByFactoryIdAndUploadStatus(String factoryId, UploadStatus uploadStatus);

    /**
     * Count all uploads for a factory
     */
    long countByFactoryId(String factoryId);

    /**
     * Delete old uploads (for cleanup)
     */
    @Modifying
    @Query("DELETE FROM SmartBiPgExcelUpload u WHERE u.factoryId = :factoryId AND u.createdAt < :before")
    int deleteOldUploads(
            @Param("factoryId") String factoryId,
            @Param("before") LocalDateTime before);

    /**
     * Find auto-sync uploads by factory, table type, and sheet name (P1-4 idempotency)
     */
    List<SmartBiPgExcelUpload> findByFactoryIdAndDetectedTableTypeAndSheetName(
            String factoryId, String detectedTableType, String sheetName);
}
