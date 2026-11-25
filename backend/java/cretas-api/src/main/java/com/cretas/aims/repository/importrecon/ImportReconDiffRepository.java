package com.cretas.aims.repository.importrecon;

import com.cretas.aims.entity.importrecon.ImportReconDiff;
import org.springframework.data.domain.Pageable;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.stereotype.Repository;

import java.util.List;
import java.util.Optional;

@Repository
public interface ImportReconDiffRepository extends JpaRepository<ImportReconDiff, String> {

    Optional<ImportReconDiff> findByIdAndFactoryId(String id, String factoryId);

    Optional<ImportReconDiff> findByFactoryIdAndDedupKey(String factoryId, String dedupKey);

    /** 本厂差异, 业务日期新的在前。日期 / 产品筛选在服务层做 (可选参数在 JPQL 里传 null 在 PG 上要额外类型转换)。 */
    List<ImportReconDiff> findByFactoryIdAndStateOrderByBizDateDescProductCodeAsc(
            String factoryId, ImportReconDiff.State state, Pageable pageable);

    long countByFactoryIdAndState(String factoryId, ImportReconDiff.State state);
}
