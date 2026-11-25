package com.cretas.aims.entity.importrecon;

import jakarta.persistence.*;
import lombok.Getter;
import lombok.NoArgsConstructor;
import lombok.Setter;
import org.hibernate.annotations.JdbcTypeCode;
import org.hibernate.annotations.SQLDelete;
import org.hibernate.annotations.Where;
import org.hibernate.type.SqlTypes;

import java.math.BigDecimal;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.util.UUID;

/**
 * 两份来源对不上的一条差异 (V20261126_01)。只记事实与两侧出处 (文件 / sheet / 批号 / 行), ⛔ 不改批次、不改文件。
 * (factory_id, dedup_key) 活行唯一: 同 key 再跑只刷新, 不重复。金额列不读不存。
 */
@Getter
@Setter
@NoArgsConstructor
@Entity
@SQLDelete(sql = "UPDATE import_recon_diffs SET deleted_at = NOW() WHERE id = ? AND version = ?")
@Where(clause = "deleted_at IS NULL")
@Table(name = "import_recon_diffs")
public class ImportReconDiff {

    public enum State { OPEN, AUTO_CLOSED, SOURCE_REMOVED }

    @Id
    @Column(name = "id", length = 36, nullable = false)
    private String id;

    @Column(name = "factory_id", length = 50, nullable = false)
    private String factoryId;

    @Column(name = "dedup_key", length = 300, nullable = false)
    private String dedupKey;

    @Column(name = "rule", length = 32, nullable = false)
    private String rule;

    @Column(name = "biz_date")
    private LocalDate bizDate;

    @Column(name = "product_code", length = 64)
    private String productCode;

    @Column(name = "product_type_id", length = 100)
    private String productTypeId;

    /** 两侧全部批号逗号拼接, 长度不封顶。 */
    @Column(name = "lot_no", columnDefinition = "TEXT")
    private String lotNo;

    /** {kind, uploadId, fileName, sheetName, rows:[{index,text}], value, unit, present}。 */
    @JdbcTypeCode(SqlTypes.JSON)
    @Column(name = "side_a", columnDefinition = "jsonb", nullable = false)
    private String sideA;

    @JdbcTypeCode(SqlTypes.JSON)
    @Column(name = "side_b", columnDefinition = "jsonb", nullable = false)
    private String sideB;

    @Column(name = "diff_value", precision = 18, scale = 4)
    private BigDecimal diffValue;

    @Column(name = "unit", length = 16)
    private String unit;

    /** JSON 数组: 可能原因线索, 只陈述不下结论。S1 恒为空 (不引用备注原文, 备注里可能有金额)。 */
    @JdbcTypeCode(SqlTypes.JSON)
    @Column(name = "causes", columnDefinition = "jsonb", nullable = false)
    private String causes = "[]";

    @Column(name = "value_fingerprint", length = 64, nullable = false)
    private String valueFingerprint;

    @Enumerated(EnumType.STRING)
    @Column(name = "state", length = 16, nullable = false)
    private State state = State.OPEN;

    @Column(name = "trusted_side", length = 8)
    private String trustedSide;

    @Column(name = "first_run_id", length = 36, nullable = false)
    private String firstRunId;

    @Column(name = "last_run_id", length = 36, nullable = false)
    private String lastRunId;

    @Column(name = "created_at", nullable = false)
    private LocalDateTime createdAt;

    @Column(name = "updated_at", nullable = false)
    private LocalDateTime updatedAt;

    @Column(name = "deleted_at")
    private LocalDateTime deletedAt;

    @Version
    @Column(name = "version", nullable = false)
    private long version;

    @PrePersist
    void prePersist() {
        if (id == null) id = UUID.randomUUID().toString();
        LocalDateTime now = LocalDateTime.now();
        if (createdAt == null) createdAt = now;
        updatedAt = now;
    }

    @PreUpdate
    void preUpdate() {
        updatedAt = LocalDateTime.now();
    }
}
