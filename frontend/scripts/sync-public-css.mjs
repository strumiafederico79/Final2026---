// Copia tokens.css/themes.css desde css/base/ (fuente única) a public/css/base/
// (copia que el build sirve verbatim vía <link>, fuera del bundle). Corre solo
// vía prebuild/predev en package.json: editar SIEMPRE la fuente en css/base/.
import { cpSync, mkdirSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const dest = resolve(root, 'public/css/base');
mkdirSync(dest, { recursive: true });
for (const f of ['tokens.css', 'themes.css']) {
  cpSync(resolve(root, 'css/base', f), resolve(dest, f));
}
console.log('sync-public-css: tokens.css + themes.css copiados a public/css/base/');
