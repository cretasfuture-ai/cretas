package com.cretas.aims.repository.importrecon;

import com.cretas.aims.entity.importrecon.ImportReconSourceProfile;
import com.cretas.aims.entity.importrecon.ImportReconSourceProfile.Role;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.stereotype.Repository;

import java.util.Collection;
import java.util.List;
import java.util.Optional;

@Repository
public interface ImportReconSourceProfileRepository extends JpaRepository<ImportReconSourceProfile, String> {

    List<ImportReconSourceProfile> findByFactoryIdOrderByCreatedAtAsc(String factoryId);

    Optional<ImportReconSourceProfile> findByFactoryIdAndHeaderSignature(String factoryId, String headerSignature);

    List<ImportReconSourceProfile> findByFactoryIdAndEnabledTrueAndRoleIn(String factoryId, Collection<Role> roles);

    boolean existsByFactoryIdAndEnabledTrueAndRoleIn(String factoryId, Collection<Role> roles);
}
