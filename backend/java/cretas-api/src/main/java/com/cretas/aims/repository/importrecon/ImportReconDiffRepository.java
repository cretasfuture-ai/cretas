package com.cretas.aims.repository.importrecon;

import com.cretas.aims.entity.importrecon.ImportReconDiff;
import org.springframework.data.domain.Pageable;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;
import org.springframework.stereotype.Repository;

import java.time.LocalDate;
import java.util.Collection;
import java.util.List;
import java.util.Optional;

/** 日期 / 产品筛选全部下推; 不限时由服务层传哨兵值 (PG 上给可选参数传 null 要额外类型转换)。 */
@Repository
public interface ImportReconDiffRepository extends JpaRepository<ImportReconDiff, String> {

    Optional<ImportReconDiff> findByIdAndFactoryId(String id, String factoryId);

    Optional<ImportReconDiff> findByFactoryIdAndDedupKey(String factoryId, String dedupKey);

    List<ImportReconDiff> findByFactoryIdAndStateAndDedupKeyIn(String factoryId, ImportReconDiff.State state,
                                                              Collection<String> dedupKeys);

    /** 业务日期新的在前。productCode 传空串 = 不限。 */
    @Query("SELECT d FROM ImportReconDiff d WHERE d.factoryId = :factoryId AND d.state = :state "
            + "AND d.bizDate BETWEEN :from AND :to AND (:code = '' OR d.productCode = :code) "
            + "ORDER BY d.bizDate DESC, d.productCode ASC, d.id ASC")
    List<ImportReconDiff> search(@Param("factoryId") String factoryId, @Param("state") ImportReconDiff.State state,
                                 @Param("from") LocalDate from, @Param("to") LocalDate to,
                                 @Param("code") String code, Pageable pageable);

    /** 每种单位一行: [unit, 条数, 净差合计]。 */
    @Query("SELECT d.unit, COUNT(d), SUM(d.diffValue) FROM ImportReconDiff d WHERE d.factoryId = :factoryId "
            + "AND d.state = :state AND d.bizDate BETWEEN :from AND :to AND (:code = '' OR d.productCode = :code) "
            + "GROUP BY d.unit ORDER BY d.unit")
    List<Object[]> totalsByUnit(@Param("factoryId") String factoryId, @Param("state") ImportReconDiff.State state,
                                @Param("from") LocalDate from, @Param("to") LocalDate to, @Param("code") String code);

    long countByFactoryIdAndState(String factoryId, ImportReconDiff.State state);
}
