import React from 'react';
import { render, screen } from '@testing-library/react-native';
import { QIRecallTrace } from '../../screens/quality-inspector/QIRecallTrace';
import type { RecallBatchContext } from '../../services/api/qualityRecallApiClient';

const preview: RecallBatchContext = {
  batchId: 7,
  batchNumber: 'PB-007',
  productName: '召回成品',
  unit: 'kg',
  remainingInventory: 0,
  shipments: [],
};

describe('QI recall read evidence', () => {
  it('shows unknown evidence without falling back to the old zero fields', () => {
    render(<QIRecallTrace context={{
      ...preview,
      trace: {
        status: 'UNMATCHED', reason: '没查到可确认归属的成品批',
        remainingInventory: null, unit: null, finishedBatches: [],
      },
    }} />);

    expect(screen.getByText('剩余库存没查到 · 出货范围没查到')).toBeOnTheScreen();
    expect(screen.queryByText(/库存\s*0|已发\s*0/)).toBeNull();
  });

  it('shows confirmed zero, each native unit, and the unresolved candidate', () => {
    render(<QIRecallTrace context={{
      ...preview,
      traceWarning: '可按现有流程处理，成品追溯范围待核对',
      trace: {
        status: 'PARTIAL', reason: '部分成品批待核对', remainingInventory: null, unit: null,
        finishedBatches: [
          {
            id: 'fg-1', batchNumber: 'FG-007', productName: null,
            basis: 'SHARED_LINEAGE', reason: '以下为整批数据',
            remainingInventory: 0, unit: '盒',
            shipmentCoverage: 'INCOMPLETE', shipmentReason: '出货范围不全',
            shipments: [{ shipmentId: 's-7', shipmentNumber: 'SO-007', customerName: null, quantity: 3, unit: '箱' }],
          },
          {
            id: 'fg-2', batchNumber: 'FG-008', productName: null, basis: 'CANDIDATE', reason: '同计划有多个候选',
            remainingInventory: null, unit: '盒', shipments: [],
          },
        ],
      },
    }} />);

    expect(screen.getByText('FG-007')).toBeOnTheScreen();
    expect(screen.getByText('剩余库存 0 盒')).toBeOnTheScreen();
    expect(screen.getByText('SO-007 · 已发 3 箱')).toBeOnTheScreen();
    expect(screen.getByText('FG-008')).toBeOnTheScreen();
    expect(screen.getByText('同计划有多个候选。库存和出货待核对。')).toBeOnTheScreen();
    expect(screen.getByText('以下为整批数据')).toBeOnTheScreen();
    expect(screen.getByText('出货范围不全')).toBeOnTheScreen();
    expect(screen.getByText('可按现有流程处理，成品追溯范围待核对')).toBeOnTheScreen();
  });
});
