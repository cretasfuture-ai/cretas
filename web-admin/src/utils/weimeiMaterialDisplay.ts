/** Display-only alias for the verified Weimei answer wording; keep source data intact. */
export function displayWeimeiMaterialAnswer(text: string, factoryId: unknown): string {
  if (factoryId !== 'FOOD_0000_001') return text;
  return text.replace(/\bFAR02 面粉/g, '面粉（FAR02）');
}
