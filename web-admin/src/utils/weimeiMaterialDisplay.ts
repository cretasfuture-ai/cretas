/** Display-only alias for the verified Weimei answer wording; keep source data intact. */
export function displayWeimeiMaterialAnswer(text: string, factoryId: unknown): string {
  if (factoryId !== 'FOOD_0000_001') return text;
  if (text === 'FAR02') return '面粉（FAR02）';
  return text.replace(/\bFAR02 面粉/g, '面粉（FAR02）');
}

/** Clone display data; never change property names or follow-up request payloads. */
export function displayWeimeiMaterialData<T>(value: T, factoryId: unknown): T {
  if (factoryId !== 'FOOD_0000_001') return value;
  const map = (item: unknown): unknown => {
    if (typeof item === 'string') return displayWeimeiMaterialAnswer(item, factoryId);
    if (Array.isArray(item)) return item.map(map);
    if (item && Object.getPrototypeOf(item) === Object.prototype) {
      return Object.fromEntries(Object.entries(item).map(([key, entry]) =>
        [key, key === 'question' ? entry : map(entry)]));
    }
    return item;
  };
  return map(value) as T;
}
