import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { displayWeimeiMaterialAnswer } from '../../../utils/weimeiMaterialDisplay';

describe('味美 FAR02 展示', () => {
  it('只替换味美已核实的物料表述', () => {
    expect(displayWeimeiMaterialAnswer('FAR01 饺子粉、FAR02 面粉', 'FOOD_0000_001'))
      .toBe('FAR01 饺子粉、面粉（FAR02）');
    expect(displayWeimeiMaterialAnswer('FAR02 面粉', 'F006')).toBe('FAR02 面粉');
    expect(displayWeimeiMaterialAnswer('FAR020 面粉、FAR02 面条', 'FOOD_0000_001'))
      .toBe('FAR020 面粉、FAR02 面条');
  });

  it('流式和普通回答均在展示时调用映射', () => {
    const source = readFileSync(resolve(__dirname, '../AIQuery.vue'), 'utf8');
    expect(source).toContain('{{ displayWeimeiMaterialAnswer(customerSafeAnswer(message.content), factoryId) }}');
    expect(source).toContain('renderAiMarkdown(displayWeimeiMaterialAnswer(customerSafeAnswer(message.content), factoryId))');
  });
});
