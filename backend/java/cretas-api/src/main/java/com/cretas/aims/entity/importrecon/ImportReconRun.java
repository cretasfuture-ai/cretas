package com.cretas.aims.entity.importrecon;

import jakarta.persistence.*;
import lombok.Getter;
import lombok.NoArgsConstructor;
import lombok.Setter;
import org.hibernate.annotations.JdbcTypeCode;
import org.hibernate.type.SqlTypes;

import java.time.LocalDate;
import java.time.LocalDateTime;
import java.util.UUID;

/**
 * 文件导入后对账的一次运行 (V20261126_01)。PENDING = 已入队待执行 (每厂最多一条, 部分唯一索引),
 * RUNNING = Worker 已认领。NOT_MEASURED / FAILED 必带原因 ({@code notMeasured}), ⛔ 不当「没有问题」。
 */
@Getter
@Setter
@NoArgsConstructor
@Entity
@Table(name = "import_recon_runs")
public class ImportReconRun {

    public enum Status { PENDING, RUNNING, MEASURED, PARTIAL, NOT_MEASURED, FAILED }

    public enum Trigger { UPLOAD, RETRY, CONFIRM, DELETE, MANUAL, DAILY_SWEEP }

    @Id
    @Column(name = "id", length = 36, nullable = false)
    private String id;

    @Column(name = "factory_id", length = 50, nullable = false)
    private String factoryId;

    @Enumerated(EnumType.STRING)
    @Column(name = "trigger_source", length = 32, nullable = false)
    private Trigger triggerSource;

    /** JSON 数组 [uploadId, ...]; 空数组 = 本厂全部来源 (手动跑); 上传触发的一定非空。 */
    @JdbcTypeCode(SqlTypes.JSON)
    @Column(name = "upload_ids", columnDefinition = "jsonb", nullable = false)
    private String uploadIds = "[]";

    @Column(name = "date_from")
    private LocalDate dateFrom;

    @Column(name = "date_to")
    private LocalDate dateTo;

    @Enumerated(EnumType.STRING)
    @Column(name = "status", length = 16, nullable = false)
    private Status status;

    /** JSON 数组 [{code, reason, count, examples}]: 没核的东西按类合并 (ImportReconNotMeasured)。 */
    @JdbcTypeCode(SqlTypes.JSON)
    @Column(name = "not_measured", columnDefinition = "jsonb", nullable = false)
    private String notMeasured = "[]";

    @Column(name = "compared_count", nullable = false)
    private int comparedCount;

    @Column(name = "found_count", nullable = false)
    private int foundCount;

    @Column(name = "auto_closed_count", nullable = false)
    private int autoClosedCount;

    @Column(name = "started_at", nullable = false)
    private LocalDateTime startedAt;

    @Column(name = "finished_at")
    private LocalDateTime finishedAt;

    @Column(name = "created_at", nullable = false)
    private LocalDateTime createdAt;

    @Column(name = "updated_at", nullable = false)
    private LocalDateTime updatedAt;

    @Version
    @Column(name = "version", nullable = false)
    private long version;

    @PrePersist
    void prePersist() {
        if (id == null) id = UUID.randomUUID().toString();
        LocalDateTime now = LocalDateTime.now();
        if (startedAt == null) startedAt = now;
        if (createdAt == null) createdAt = now;
        updatedAt = now;
    }

    @PreUpdate
    void preUpdate() {
        updatedAt = LocalDateTime.now();
    }
}
