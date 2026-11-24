import type { ChartConfig } from '@/api/smartbi';

export interface FollowUp { label: string; question: string }
type Cell = string | { value: number; display: string } | null;
export interface AnswerTable {
  type: 'table';
  columns: Array<{ label: string; kind: 'text' | 'number' | 'percent'; unit?: string }>;
  rows: Cell[][];
  rowCount: number;
  previewRows: number;
  initialView: 'table' | 'chart';
  tableCollapsed: boolean;
  truncated?: boolean;
}
type Block = AnswerTable
  | { type: 'metrics'; items: Array<{ label: string; display: string; context?: string }> }
  | { type: 'note'; text: string }
  | { type: 'details'; kind: 'dates'; title: string; items: Array<{ label: string; values: string[] }> }
  | { type: 'details'; kind: 'fields'; title: string; fields: string[]; followUps?: FollowUp[] }
  | { type: 'details'; kind: 'calculation'; title: string; fields: string[]; formula: string; filter: string; scope: string; dateRange?: [string, string] };

export interface AnswerBlocks {
  schema: 1;
  conclusion: { text: string; emphasis: string[] };
  items: Block[];
}

export function answerTable(blocks?: AnswerBlocks) {
  return blocks?.items.find(block => block.type === 'table');
}

const record = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === 'object' && !Array.isArray(value);
const text = (value: unknown): value is string => typeof value === 'string';
const texts = (value: unknown): value is string[] => Array.isArray(value) && value.every(text);
const optionalText = (value: unknown) => value === undefined || text(value);
const isCell = (cell: unknown) => cell === null || text(cell)
  || (record(cell) && typeof cell.value === 'number' && Number.isFinite(cell.value) && text(cell.display));

function isTable(block: Record<string, unknown>): boolean {
  const { columns, rows, rowCount, previewRows, initialView, tableCollapsed, truncated } = block;
  if (!Array.isArray(columns) || !columns.length || !Array.isArray(rows)
    || typeof rowCount !== 'number' || !Number.isSafeInteger(rowCount) || rowCount < 2) return false;
  return rows.length === Math.min(rowCount, 500)
    && previewRows === (rowCount > 20 ? 10 : rowCount)
    && (rowCount > 500 ? truncated === true : truncated === undefined || truncated === false)
    && (initialView === 'chart' || initialView === 'table') && typeof tableCollapsed === 'boolean'
    && columns.every(column => record(column) && text(column.label) && optionalText(column.unit)
      && (column.kind === 'text' || column.kind === 'number' || column.kind === 'percent'))
    && rows.every(row => Array.isArray(row) && row.length === columns.length && row.every(isCell));
}

function isBlock(value: unknown): value is Block {
  if (!record(value)) return false;
  switch (value.type) {
    case 'table': return isTable(value);
    case 'note': return text(value.text);
    case 'metrics': return Array.isArray(value.items) && value.items.length > 0 && value.items.length <= 4
      && value.items.every(item => record(item) && text(item.label) && text(item.display) && optionalText(item.context));
    case 'details': {
      if (!text(value.title)) return false;
      switch (value.kind) {
        case 'dates': return Array.isArray(value.items)
          && value.items.every(item => record(item) && text(item.label) && texts(item.values));
        case 'fields': return texts(value.fields) && (value.followUps === undefined
          || (Array.isArray(value.followUps) && value.followUps.length <= 2
            && value.followUps.every(item => record(item) && text(item.label) && text(item.question))));
        case 'calculation': return texts(value.fields) && text(value.formula) && text(value.filter) && text(value.scope)
          && (value.dateRange === undefined || (texts(value.dateRange) && value.dateRange.length === 2));
        default: return false;
      }
    }
    default: return false;
  }
}

export function parseAnswerBlocks(value: unknown): AnswerBlocks | undefined {
  if (!record(value) || value.schema !== 1 || !record(value.conclusion)
    || !text(value.conclusion.text) || !value.conclusion.text.trim() || !texts(value.conclusion.emphasis)
    || !Array.isArray(value.items) || !value.items.length || !value.items.every(isBlock)) return undefined;
  return { schema: 1, conclusion: { text: value.conclusion.text, emphasis: value.conclusion.emphasis }, items: value.items };
}

export function chartForAnswerTable(chart: ChartConfig | undefined, table: AnswerTable): ChartConfig | undefined {
  if (!chart) return undefined;
  const axisStyle = (axis: unknown) => record(axis)
    ? { ...axis, axisLabel: { ...(record(axis.axisLabel) ? axis.axisLabel : {}), fontSize: 13 } }
    : axis;
  const { xAxis, yAxis } = chart.option;
  const option = { ...chart.option, xAxis: axisStyle(xAxis), yAxis: axisStyle(yAxis) };
  if (!table.truncated) return { ...chart, option };
  const axis = option?.xAxis;
  const series = chart.option.series;
  // The upload contract produces categorical charts in table order.
  if (!record(axis) || axis.type !== 'category' || !Array.isArray(axis.data) || axis.data.length !== table.rowCount
    || !Array.isArray(series) || !series.length) return undefined;
  const cap = table.rows.length;
  const shown = series.flatMap(item => record(item) && Array.isArray(item.data) && item.data.length === table.rowCount
    ? [{ ...item, data: item.data.slice(0, cap) }]
    : []);
  if (shown.length !== series.length) return undefined;
  return { ...chart, option: { ...option, xAxis: { ...axis, data: axis.data.slice(0, cap) }, series: shown } };
}

export function emphasisParts(conclusion: AnswerBlocks['conclusion']) {
  const { text: content, emphasis } = conclusion;
  const patterns = [...new Set(emphasis.filter(Boolean))].sort((a, b) => b.length - a.length)
    .map(part => part.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
  if (!patterns.length) return [{ text: content, strong: false }];
  return content.split(new RegExp(`(${patterns.join('|')})`, 'g'))
    .map((part, index) => ({ text: part, strong: index % 2 === 1 }));
}

export function columnHeading(column: AnswerTable['columns'][number]): string {
  return column.unit ? `${column.label} (${column.unit})` : column.label;
}

export function cellDisplay(cell: Cell, column: AnswerTable['columns'][number]): string {
  if (cell === null) return '';
  if (typeof cell === 'string') return cell;
  return column.kind === 'percent' && !cell.display.endsWith('%') ? `${cell.display}%` : cell.display;
}

export function excelTableRows(table: AnswerTable, notice: string) {
  return [
    table.columns.map(columnHeading),
    ...table.rows.map(row => row.map(cell => cell && typeof cell === 'object' ? cell.value : cell)),
    ...(table.truncated ? [[], [notice]] : []),
  ];
}

export async function copyAnswerTable(table: AnswerTable, notice: string) {
  const rows = [table.columns.map(columnHeading), ...table.rows.map(row =>
    row.map((cell, index) => cellDisplay(cell, table.columns[index]!)))];
  const clipboardTable = document.createElement('table');
  rows.forEach((row, index) => {
    const tr = clipboardTable.insertRow();
    row.forEach(value => {
      const cell = document.createElement(index === 0 ? 'th' : 'td');
      cell.textContent = value;
      tr.append(cell);
    });
  });
  const caption = table.truncated ? clipboardTable.createCaption() : null;
  if (caption) caption.textContent = notice;
  const plain = rows.map(row => row.join('\t')).join('\n') + (caption ? `\n${notice}` : '');
  if (typeof ClipboardItem === 'undefined' || !navigator.clipboard.write) {
    await navigator.clipboard.writeText(plain);
    return;
  }
  await navigator.clipboard.write([new ClipboardItem({
    'text/html': new Blob([clipboardTable.outerHTML], { type: 'text/html' }),
    'text/plain': new Blob([plain], { type: 'text/plain' }),
  })]);
}
