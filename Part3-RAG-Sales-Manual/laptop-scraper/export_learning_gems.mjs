// Export the IBM Power learning app's gems and worlds to JSON for the RAG ingest.
//
//   node export_learning_gems.mjs [path to ibm-power-learning-app] [output file]
//
// Reads src/data/gems.js (the data the live learning app is built from), so the RAG corpus and the
// game never drift apart. Quiz content (lock_content, failure_clue, journal examples) is left out:
// it is game mechanics, not documentation.
import { pathToFileURL, fileURLToPath } from 'node:url';
import { writeFileSync, mkdirSync } from 'node:fs';
import { dirname, resolve, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const appDir = resolve(process.argv[2] || 'C:/BobWorkSpace/ibm-power-learning/ibm-power-learning-app');
const outFile = resolve(process.argv[3] || join(here, 'corpus', 'learning', 'gems.json'));

const { WORLDS, GEMS } = await import(pathToFileURL(join(appDir, 'src', 'data', 'gems.js')).href);

const worlds = {};
for (const w of Object.values(WORLDS)) {
  worlds[w.id] = { id: w.id, name: w.name, type: w.type, universe: w.universe || 'power', tagline: w.tagline, description: w.description };
}

const gems = GEMS.filter((g) => g.fact).map((g) => ({
  id: g.id,
  world: g.world,
  name: g.name,
  fact: g.fact,
  facets: (g.value_facets || []).map((f) => ({
    name: f.facet_name,
    ibm_power_seller: f.ibm_power_seller || '',
    ibm_brand_seller: f.ibm_brand_seller || '',
    business_partner: f.business_partner || '',
  })),
}));

mkdirSync(dirname(outFile), { recursive: true });
writeFileSync(outFile, JSON.stringify({ worlds, gems }, null, 1), 'utf8');
console.log(`${gems.length} gems, ${Object.keys(worlds).length} worlds -> ${outFile}`);
