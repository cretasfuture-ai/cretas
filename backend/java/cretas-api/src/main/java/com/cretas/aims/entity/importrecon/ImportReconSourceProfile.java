package com.cretas.aims.entity.importrecon;

import jakarta.persistence.*;
import lombok.Getter;
import lombok.NoArgsConstructor;
import lombok.Setter;
import org.hibernate.annotations.JdbcTypeCode;
import org.hibernate.type.SqlTypes;

import java.time.LocalDateTime;
import java.util.UUID;

/**
 * 本厂要核对的一个来源 (V20261126_01): 表头签名 → 角色 + 哪一列是什么。
 * 没有任何 enabled 的配置 ⇒ 该厂上传不入队、对账不读任何数据 (默认全厂关)。
 */
@Getter
@Setter
@NoArgsConstructor
@Entity
@Table(name = "import_recon_source_profiles")
public class ImportReconSourceProfile {

    /** S1 只核 OUTPUT_BY_LOT / OUTPUT_BY_DAY, 另外两种接口不收、引擎不读。 */
    public enum Role { OUTPUT_BY_LOT, OUTPUT_BY_DAY, STAGE_RECORD, PLAN }

    @Id
    @Column(name = "id", length = 36, nullable = false)
    private String id;

    @Column(name = "factory_id", length = 50, nullable = false)
    private String factoryId;

    @Column(name = "header_signature", length = 128, nullable = false)
    private String headerSignature;

    @Enumerated(EnumType.STRING)
    @Column(name = "role", length = 24, nullable = false)
    private Role role;

    /** 见 ImportReconColumnMap。 */
    @JdbcTypeCode(SqlTypes.JSON)
    @Column(name = "column_map", columnDefinition = "jsonb", nullable = false)
    private String columnMap = "{}";

    @Column(name = "work_process_id", length = 100)
    private String workProcessId;

    @Column(name = "independent", nullable = false)
    private boolean independent = true;

    @Column(name = "enabled", nullable = false)
    private boolean enabled = true;

    @Column(name = "created_at", nullable = false)
    private LocalDateTime createdAt;

    @Column(name = "updated_at", nullable = false)
    private LocalDateTime updatedAt;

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
