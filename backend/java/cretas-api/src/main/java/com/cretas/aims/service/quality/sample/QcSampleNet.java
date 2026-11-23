package com.cretas.aims.service.quality.sample;

import com.cretas.aims.entity.quality.QcSampleConsumption.StockType;
import com.cretas.aims.repository.quality.QcSampleStockMovementRepository;

import java.math.BigDecimal;

/** 抽样消耗净额的只读口径 (已扣 − 已冲)。 */
public final class QcSampleNet {

    private QcSampleNet() {}

    /** 原料 / 在制批次的抽样净额; 仓储没装配 (手工构造的单测) 或没有流水 = 0。 */
    public static BigDecimal ofMaterial(QcSampleStockMovementRepository repository, String factoryId, String batchId) {
        BigDecimal net = repository == null ? null : repository.netConsumed(factoryId, StockType.MATERIAL_BATCH, batchId);
        return net == null ? BigDecimal.ZERO : net;
    }
}
