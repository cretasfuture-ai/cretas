package com.cretas.aims.service.inventory;

import com.cretas.aims.entity.inventory.FinishedGoodsBatch;
import com.cretas.aims.entity.product.ProductPackagingSpec;
import com.cretas.aims.repository.product.ProductPackagingSpecRepository;
import com.cretas.aims.service.unit.impl.UnitContractServiceImpl;

import java.math.BigDecimal;
import java.util.List;

public final class FinishedGoodsPackagingSnapshot {
    private FinishedGoodsPackagingSnapshot() {
    }

    /** Freeze the unique, active, compatible default carton specification when creating a batch. */
    public static void freeze(FinishedGoodsBatch batch, ProductPackagingSpecRepository specifications) {
        if (specifications == null) {
            return;
        }
        List<ProductPackagingSpec> activeCaseSpecs = specifications
                .findByFactoryIdAndProductTypeIdAndActiveTrueOrderBySortOrderAscCreatedAtAsc(
                        batch.getFactoryId(), batch.getProductTypeId()).stream()
                .filter(spec -> isCartonUnit(spec.getPackageUnit()))
                .toList();
        if (activeCaseSpecs.size() != 1) {
            return;
        }
        activeCaseSpecs.stream()
                .filter(spec -> Boolean.TRUE.equals(spec.getDefaultSpec()))
                .filter(spec -> FgQuantityUnitConverter.hasPackagingSpec(
                        spec.getPackageUnit(), spec.getBaseUnit(), spec.getConversionFactor()))
                .filter(spec -> !isCartonUnit(batch.getUnit())
                        && FgQuantityUnitConverter.convert(BigDecimal.ONE, batch.getUnit(), spec.getBaseUnit(), null) != null)
                .findFirst()
                .ifPresent(spec -> {
                    batch.setPackagingSpecId(spec.getId());
                    batch.setPackagingSpecName(spec.getName());
                    batch.setPackagingUnit(spec.getPackageUnit());
                    batch.setPackagingBaseUnit(spec.getBaseUnit());
                    batch.setPackagingFactor(spec.getConversionFactor());
                });
    }

    private static boolean isCartonUnit(String unit) {
        return "箱".equals(UnitContractServiceImpl.crossLanguageCode(unit));
    }
}
