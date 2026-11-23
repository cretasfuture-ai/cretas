import { useT } from './useT';

/** Resolve actual page references when source tests assert specific UI copy. */
export function sourceWithChinese(source: string): string {
  const { zh } = useT();
  return source
    .replace(/\{\{\s*t\('([\w.]+)'\)\s*\}\}/g, (_, key: string) => zh(key))
    .replace(/:([\w-]+)="t\('([\w.]+)'\)"/g, (_, attribute: string, key: string) => `${attribute}="${zh(key)}"`)
    .replace(/\bt\('([\w.]+)', \{ ((?:value\d+: String\([^\n]*?\)(?:, )?)+) \}\)/g, (_, key: string, args: string) => {
      const values = Object.fromEntries(
        [...args.matchAll(/(value\d+): String\((.*?)\)(?:, (?=value\d+:)|$)/g)].map(
          ([, name, expression]) => [name, '${' + expression + '}'],
        ),
      );
      return '`' + zh(key, values).replaceAll('\n', '\\n') + '`';
    })
    .replace(/\bt\('([\w.]+)'\)/g, (_, key: string) => `'${zh(key)}'`);
}
