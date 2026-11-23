import React from 'react';
import { Text, View } from 'react-native';
import type { RecallBatchContext } from '../../services/api/qualityRecallApiClient';
import { shared } from './qualityClosureShared';

export function QIRecallTrace({ context }: { context: RecallBatchContext }) {
  const { trace, operationBlockedReason, traceWarning } = context;
  return (
    <View style={shared.card} testID="qi-recall-trace">
      {trace?.reason && <Text style={shared.note}>{trace.reason}</Text>}
      {traceWarning && <Text style={shared.note}>{traceWarning}</Text>}
      {!trace?.finishedBatches.length && <Text style={shared.cardSub}>剩余库存没查到 · 出货范围没查到</Text>}
      {trace?.finishedBatches.map((batch) => (
        <View key={batch.id} style={{ marginBottom: 8 }}>
          <Text style={shared.cardTitle}>{batch.batchNumber}{batch.productName ? ` · ${batch.productName}` : ''}</Text>
          {batch.basis === 'CANDIDATE' ? (
            <Text style={shared.cardSub}>{batch.reason}。库存和出货待核对。</Text>
          ) : (
            <>
              {batch.basis === 'SHARED_LINEAGE' && <Text style={shared.note}>{batch.reason}</Text>}
              <Text style={shared.cardSub}>
                剩余库存 {batch.remainingInventory == null ? '没查到' : `${batch.remainingInventory} ${batch.unit || ''}`}
              </Text>
              {batch.shipmentCoverage === 'INCOMPLETE'
                ? <Text style={shared.note}>{batch.shipmentReason}</Text>
                : batch.shipments.length === 0 && <Text style={shared.cardSub}>没查到本成品批的出货记录</Text>}
              {batch.shipments.map((shipment, index) => (
                <Text key={`${shipment.shipmentId}-${index}`} style={shared.cardSub}>
                  {shipment.shipmentNumber}{shipment.customerName ? ` · ${shipment.customerName}` : ''}
                  {' · 已发 '}{shipment.quantity} {shipment.unit || '单位未登记'}
                  {shipment.status === 'RETURNED' ? ' · 已退回' : ''}
                </Text>
              ))}
            </>
          )}
        </View>
      ))}
      {operationBlockedReason && <Text style={shared.note}>{operationBlockedReason}</Text>}
    </View>
  );
}
