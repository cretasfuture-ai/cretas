package com.cretas.aims.repository.importrecon;

import com.cretas.aims.entity.importrecon.ImportReconRun;
import jakarta.persistence.LockModeType;
import org.springframework.data.domain.Pageable;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Lock;
import org.springframework.data.jpa.repository.Modifying;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;
import org.springframework.stereotype.Repository;

import java.time.LocalDateTime;
import java.util.List;
import java.util.Optional;

@Repository
public interface ImportReconRunRepository extends JpaRepository<ImportReconRun, String> {

    /** 本厂唯一的待执行运行, 加行锁: 并发入队时合并 upload_ids 不丢。 */
    @Lock(LockModeType.PESSIMISTIC_WRITE)
    @Query("SELECT r FROM ImportReconRun r WHERE r.factoryId = :factoryId AND r.status = :status")
    List<ImportReconRun> lockByFactoryIdAndStatus(@Param("factoryId") String factoryId,
                                                  @Param("status") ImportReconRun.Status status);

    List<ImportReconRun> findByFactoryIdOrderByStartedAtDesc(String factoryId, Pageable pageable);

    Optional<ImportReconRun> findByIdAndFactoryId(String id, String factoryId);

    long countByFactoryIdAndStatus(String factoryId, ImportReconRun.Status status);

    List<ImportReconRun> findByStatusOrderByStartedAtAsc(ImportReconRun.Status status, Pageable pageable);

    /** 条件更新: 只有当前状态仍是 {@code from} 才改成 {@code to}; 返回 1 = 改成功。 */
    @Modifying(clearAutomatically = true, flushAutomatically = true)
    @Query("UPDATE ImportReconRun r SET r.status = :to, r.updatedAt = :now WHERE r.id = :id AND r.status = :from")
    int transition(@Param("id") String id, @Param("from") ImportReconRun.Status from,
                   @Param("to") ImportReconRun.Status to, @Param("now") LocalDateTime now);

    /** 认领: 只有仍是 PENDING 的才能变 RUNNING; 返回 1 = 认领成功。 */
    default int claim(String id, LocalDateTime now) {
        return transition(id, ImportReconRun.Status.PENDING, ImportReconRun.Status.RUNNING, now);
    }

    /** 卡在 RUNNING 太久的 (Worker 进程中途退出) 要能被发现并标 FAILED。 */
    List<ImportReconRun> findByStatusAndUpdatedAtBefore(ImportReconRun.Status status, LocalDateTime before);
}
