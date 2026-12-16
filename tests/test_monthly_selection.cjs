const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');

const source=fs.readFileSync(path.join(__dirname,'../scripts/monthly.js'),'utf8');
const selection=source.slice(source.indexOf('const approvedEditions='),source.indexOf('const src='));
const article=(title,date,url,type='全文已查核')=>({title,date,url,type,takeaway:'原文已查核'});
const reviewed={review_status:'human_approved',published:'2026-12-14',period:'2026-11-30–2026-12-06',news:[
  article('冷燙技術','2026-11-30','https://example.org/a?utm_source=news'),
  article('熱燙設備','2026-11-20','https://example.org/b'),
  article('熱燙設備','2026-11-20','https://example.org/b/#toc'),
  article('數位燙金','2026-12-01','https://example.org/c'),
  article('仍待查核','2026-11-12','https://example.org/d','待人工查核原文'),
  article('錯誤日期','2026-11-31','https://example.org/e')
]};
const preview={published:'2026-11-14',news:[article('預覽情報','2026-11-14','https://example.org/f')]};
const legacy={review_status:'reviewed',published:'2026-11-20',news:[
  article('箔膜材料','2026-11-03','https://example.org/g')
]};
const data={editions:[reviewed,preview,legacy]};
function titles(month){
  return Array.from(vm.runInNewContext(selection+'\nnews.map(x=>x.title);',{data,month,URL}));
}
assert.deepEqual(titles('2026-11'),['冷燙技術','熱燙設備','箔膜材料']);
assert.deepEqual(titles('2026-12'),['數位燙金']);
assert.deepEqual(titles('2026-10'),[]);
console.log('Monthly selection tests passed (late approval, cross-month week, unapproved, duplicate, legacy and empty).');
