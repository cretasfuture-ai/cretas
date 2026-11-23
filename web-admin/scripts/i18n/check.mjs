import { gitRead, liveRead, readGlossary, readManifest, webRoot } from './catalogs.mjs';
import { gateLocaleLiterals, literalInventory } from './locale-literals.mjs';
import { catalogStatus, gateCatalogs } from './status.mjs';

export function checkI18n(base, head) {
  const previous = gitRead(base);
  const read = head === '--working-tree' ? liveRead : gitRead(head);
  const manifest = readManifest(read);
  const rawBaseManifest = previous(webRoot + '/locales.json');
  const baseManifest = rawBaseManifest ? JSON.parse(rawBaseManifest) : manifest;
  const rows = catalogStatus({ manifest, read, previous });
  const baseRows = catalogStatus({ manifest: baseManifest, read: previous, glossary: readGlossary(previous) });
  const inventory = literalInventory(manifest);
  const failures = [...gateCatalogs(rows, baseRows), ...gateLocaleLiterals(inventory)];
  for (const row of rows.filter(row => row.status === 'draft')) {
    console.log('Draft ' + row.code + '/' + row.module + ': ' + JSON.stringify(row.counts));
  }
  for (const failure of failures) console.error(failure);
  const literals = Object.values(inventory).reduce((sum, hits) => sum + hits.length, 0);
  console.log('i18n: checked ' + rows.length + ' locale/module pairs and ' + literals +
    ' locale literal occurrences; ' + failures.length + ' violations.');
  return failures.length > 0;
}
