import {readFile} from 'node:fs/promises';
import {join} from 'node:path';
import {pathToFileURL} from 'node:url';
const [root, file] = process.argv.slice(2);
const {writingMaterials} = await import(pathToFileURL(join(root,'src','writing-evidence.mjs')));
const packet = JSON.parse(await readFile(file,'utf8'));
for (const row of packet.evidence) {
  const matches = writingMaterials({evidence:packet.evidence},row.title,{body:'['+row.number+']'});
  if (!matches.some(item=>item.id===row.id && item.locator===row.locator)) throw Error('missing writing evidence '+row.id);
}
console.log('writing evidence accepted', packet.evidence.length);
