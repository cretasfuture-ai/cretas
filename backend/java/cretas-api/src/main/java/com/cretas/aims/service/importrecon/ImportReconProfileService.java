package com.cretas.aims.service.importrecon;

import com.cretas.aims.entity.importrecon.ImportReconSourceProfile;
import com.cretas.aims.exception.BusinessException;
import com.cretas.aims.repository.importrecon.ImportReconSourceProfileRepository;
import com.fasterxml.jackson.databind.JsonNode;
import lombok.RequiredArgsConstructor;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.List;
import java.util.Set;

/**
 * 来源配置的读写。存的时候拿本厂一次真实上传的表头算签名 (与匹配共用 {@link ImportReconEngine#headerSignature}),
 * 并核对点名的列都在这份表头上; 别厂的上传 id 等同不存在 (404)。
 */
@Service
@RequiredArgsConstructor
public class ImportReconProfileService {

    /** enabled / independent 必填: 启用一个来源要明确写, 不靠默认值。 */
    public record SaveRequest(Long uploadId, String role, JsonNode columnMap, Boolean independent, Boolean enabled) {
    }

    private final ImportReconSourceProfileRepository profiles;
    private final ObjectProvider<ImportReconSourceLoader> loader;

    @Transactional(readOnly = true)
    public List<ImportReconSourceProfile> list(String factoryId) {
        return profiles.findByFactoryIdOrderByCreatedAtAsc(factoryId);
    }

    @Transactional
    public ImportReconSourceProfile save(String factoryId, SaveRequest req) {
        if (req == null || req.uploadId() == null) throw new BusinessException(400, "要写明按哪次上传的表头配置 (uploadId)");
        if (req.enabled() == null || req.independent() == null) {
            throw new BusinessException(400, "enabled 和 independent 都要写明");
        }
        ImportReconSourceProfile.Role role = role(req.role());
        ImportReconColumnMap map;
        try {
            map = ImportReconColumnMap.parse(req.columnMap());
        } catch (IllegalArgumentException e) {
            throw new BusinessException(400, e.getMessage());
        }
        if (role == ImportReconSourceProfile.Role.OUTPUT_BY_LOT && map.lot() == null) {
            throw new BusinessException(400, "按批号的产量表必须写明批号列");
        }
        ImportReconSourceLoader l = loader.getIfAvailable();
        if (l == null) throw new BusinessException(503, "本环境没有启用上传库, 读不到表头");
        Set<String> headers = ImportReconEngine.headersOf(
                l.sample(factoryId, req.uploadId(), ImportReconEngine.HEADER_SAMPLE_ROWS));
        if (headers.isEmpty()) throw new BusinessException(404, "本厂没有这次上传");
        List<String> missing = map.missingFrom(headers);
        if (!missing.isEmpty()) {
            throw new BusinessException(400, "这次上传的表头里没有这些列: " + String.join("、", missing));
        }
        String signature = ImportReconEngine.headerSignature(headers);
        ImportReconSourceProfile p = profiles.findByFactoryIdAndHeaderSignature(factoryId, signature)
                .orElseGet(ImportReconSourceProfile::new);
        p.setFactoryId(factoryId);
        p.setHeaderSignature(signature);
        p.setRole(role);
        p.setColumnMap(req.columnMap().toString());
        p.setIndependent(req.independent());
        p.setEnabled(req.enabled());
        try {
            return profiles.saveAndFlush(p);
        } catch (DataIntegrityViolationException e) {
            throw new BusinessException(409, "同一种表头刚被别人配置过, 刷新后再改")
                    .withHint("刷新配置列表，确认别人刚存的内容后再改");
        }
    }

    private static ImportReconSourceProfile.Role role(String v) {
        for (ImportReconSourceProfile.Role r : ImportReconRunStore.ROLES) {
            if (r.name().equals(v)) return r;
        }
        throw new BusinessException(400, "来源类型只能是 OUTPUT_BY_DAY 或 OUTPUT_BY_LOT");
    }
}
