import fs from 'node:fs';
import path from 'node:path';
const config = fs.existsSync('.openai/hosting.json') ? '.openai/hosting.json' : '.openai/hosting.example.json';
const manifest = JSON.parse(fs.readFileSync(config));
if(manifest.static || manifest.r2 !== 'BUCKET') throw Error('Private storage required.');
const ui = {};
for (const filename of ['index.html','icon.svg','lab.css','lab.js','archive.js','measurements.js','pages.js','plots.js']) {
  ui['/'+filename] = fs.readFileSync(path.join('ui',filename),'utf8');
}
const compiled = ['const ui = '+JSON.stringify(ui)+';', 'const loginTemplate = '+JSON.stringify(fs.readFileSync('ui/login.html','utf8'))+';',fs.readFileSync('worker/index.js','utf8')];
for (const name of ['dist/.openai','dist/server']) fs.mkdirSync(name,{recursive:true});
fs.copyFileSync(config,'dist/.openai/hosting.json');
fs.writeFileSync('dist/server/index.js', compiled.join('\n'));
