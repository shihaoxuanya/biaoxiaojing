(()=>{
const root=document.getElementById('bid-glass');
const screen=root.querySelector('.scene'), tool=root.querySelector('.bar button');
const sym=k=>'<svg class="sym" aria-hidden="true"><use href="#bp-'+k+'"/></svg>';
const act=(k,label,style='mainact',icon='')=>'<button type="button" class="'+style+'" data-action="'+k+'">'+(icon?sym(icon):'')+label+'</button>';
const box=(head,sub,body='')=>'<div class="pane"><div class="inner"><h2 class="headline">'+head+'</h2><p class="sub">'+sub+'</p>'+body+'</div></div>';
const buttons=(a,b='')=>'<div class="btline">'+a+b+'</div>';
const pair=(a,b)=>'<div class="line"><span>'+a+'</span><b>'+b+'</b></div>';
const doc=(a,b,ext='W')=>'<div class="docline"><span class="ext '+(ext==='PDF'?'pdf':ext==='X'?'excel':'')+'">'+ext+'</span><div class="meta">'+a+'<small>'+b+'</small></div></div>';

const bridge=window.chrome.webview;
const send=(cmd,more={})=>bridge.postMessage({cmd,...more});
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const link=(k,label)=>act(k,label,'subact');
const tools=(...items)=>'<div class="tools">'+items.join('')+'</div>';
const note=x=>'<div class="except">'+x+'</div>';
const small=x=>'<p class="mini">'+x+'</p>';
const good=x=>'<span>'+sym('check')+x+'</span>';
const icon=name=>/\.pdf$/i.test(name)?'PDF':/\.xls/i.test(name)?'X':'W';
const isPending=r=>!['cleaned','unchanged','ready'].includes(r.status);
const status={ready:'可清理',unchanged:'无需清理',cleaned:'复检通过',partial:'部分清理，仍需复核',review:'待人工复核',failed:'未完成',cancelled:'已取消'};
let catalog=[],timer=null,finish=null,activeKey='',revealing=false,queued=null;
const reduced=()=>window.matchMedia('(prefers-reduced-motion: reduce)').matches;
let stage='boot',result=null,working=false;
function show(next,html){
 stage=next;
 tool.disabled=false;
 tool.hidden=['busy','boot'].includes(next);
 const secondary=['scope','details'].includes(next);
 tool.dataset.action=next==='start'?'scope':secondary?'back':'again';
 tool.innerHTML=next==='start'?sym('info')+'检查范围':secondary?'返回':'重新选择';
 screen.innerHTML=html;
 window.scrollTo(0,0);
}
function start(){
 result=null;
 show('start','');
 screen.append(root.querySelector('#bp-intro').content.cloneNode(true));
 const tiles=screen.querySelector('.mini-catalog');
 tiles.innerHTML=catalog.map(c=>'<span>'+sym(c.id)+esc(c.short)+'</span>').join('');
}
function scope(){
 show('scope','<div class="full-scope"><h2 class="headline">文件内的八类检查</h2><p class="sub">按文件格式检查可读取的内容，正文、单元格和图片文字不参与匹配。</p>'+
  '<div class="scope-list">'+catalog.map(c=>'<section>'+sym(c.id)+'<b>'+esc(c.name)+'</b><p>'+esc(c.scope)+'</p></section>').join('')+'</div>'+
  buttons(act('back','返回首页'))+'</div>');
}
function outcome(c){
 const lead={checked:'check',review:'info',limited:'info',retained:'info',removed:'check',found:'clear'}[c.state];
 let label=c.label;
 if(c.state==='review'&&(c.removed||c.clean))label=(c.removed?'已清 '+c.removed:'可清 '+c.clean)+' · '+label;
 if(c.state==='review'&&c.retained)label='未清理 '+c.retained+' · '+label;
 return (lead?sym(lead):'')+esc(label);
}
function lines(list,loading=false){
 return list.map(c=>'<div class="audit-line" data-state="'+(loading?'waiting':esc(c.state))+'">'+sym(c.id)+'<b>'+esc(c.name)+'</b><small>'+esc(c.brief)+'</small><em>'+(loading?'待核对':outcome(c))+'</em></div>').join('');
}
function resetMotion(){
 clearTimeout(timer);timer=null;finish=null;revealing=false;queued=null;
}
function mark(el,state,text){
 el.dataset.state=state;
 el.querySelector('em').innerHTML=text;
 el.classList.toggle('done',!['live','waiting'].includes(state));
}
function busy(title){
 resetMotion();
 activeKey='';working=true;
 show('busy','<div class="audit"><div class="audit-head"><div class="scanner">'+sym('scan')+'</div><div class="audit-title"><h2>'+esc(title)+'</h2><p>在本机读取文件</p></div><span class="tally"></span></div>'+
  '<div class="checklist"><div class="audit-meter idle"><i></i></div><div class="audit-list">'+lines(catalog,true)+'</div></div>'+
  '<div class="audit-bottom"><span>仅处理文件属性和底层标识</span>'+link('cancel','取消')+'</div></div>');
}
function reveal(msg){
 const checks=msg.checks,area=screen.querySelector('.audit-list'),meter=screen.querySelector('.audit-meter');
 area.innerHTML=lines(checks,true);
 const rows=[...area.children],tally=screen.querySelector('.tally');
 const delay=reduced()?0:msg.total>1?45:180;
 meter.classList.remove('idle');
 revealing=true;
 let n=0;
 const step=()=>{
  if(stage!=='busy')return;
  if(n){
   const c=checks[n-1];
   mark(rows[n-1],c.state,outcome(c));
  }
  meter.firstChild.style.width=100*n/rows.length+'%';
  tally.textContent='属性 '+n+' / '+rows.length;
  if(n<rows.length){
   mark(rows[n++],'live',msg.phase==='rescan'?'复查中':'核对中');
   if(delay)timer=setTimeout(step,delay);else step();
  }else{
   const end=()=>{revealing=false;if(finish)finish();else if(queued){const next=queued;queued=null;progress(next)}};
   if(delay)timer=setTimeout(end,msg.total>1?35:230);else end();
  }
 };
 step();
}
function progress(msg){
 if(stage!=='busy')busy(msg.title);
 const button=screen.querySelector('[data-action=cancel]');
 if(!button||button.disabled)return;
 const key=(msg.operation||'')+'/'+msg.index;
 const changed=key!==activeKey;
 if(changed&&revealing&&msg.total>1&&!msg.checks&&msg.operation==='scan'){queued=msg;return}
 if(changed){
  resetMotion();
  activeKey=key;
  const area=screen.querySelector('.audit-list');
  area.innerHTML=lines(catalog,true);
  const meter=screen.querySelector('.audit-meter');
  meter.classList.add('idle');meter.firstChild.style.width='';
  screen.querySelector('.tally').textContent='';
  if(area.firstChild)mark(area.firstChild,'live','读取中');
 }
 screen.querySelector('h2').textContent=msg.title;
 screen.querySelector('.audit-title p').textContent=(msg.total>1?msg.index+' / '+msg.total+'　':'')+(msg.file||'在本机读取文件');
 const detail=screen.querySelector('.audit-bottom span');
 detail.parentElement.classList.toggle('comparing',msg.title==='正在核对版式');
 detail.textContent=msg.detail||(msg.phase==='audit'?'已读取文件，正在逐项显示检测结果':msg.phase==='rescan'?'已重读副本，正在复查各类属性':'仅在本机处理，保留原件');
 if(msg.checks?.length){
  resetMotion();
  reveal(msg);
 }else if(msg.operation==='clean'&&msg.title.includes('分类保存')){
  screen.querySelector('.audit-list').innerHTML=lines(result?.rows?.[msg.index-1]?.checks||[]);
  detail.textContent='沿用原件检测结果，未改写文件';
 }else if(msg.operation==='clean'&&changed){
  const prev=result?.rows?.[msg.index-1]?.checks;
  if(prev)screen.querySelector('.audit-list').innerHTML=lines(prev);
 }
}
function complete(m){
 const done=()=>{resetMotion();working=false;result=m;summary()};
 if(stage==='busy'&&revealing&&!m.cancelled){
  finish=done;
  const button=screen.querySelector('[data-action=cancel]');
  if(button&&!button.disabled){
   button.dataset.action='skip';button.textContent='直接查看结果';
   return;
  }
 }
 done();
}
const network=i=>/^疑似 (?:IP|IPv6|MAC) 地址$/.test(i.kind);
const hidden=i=>/^(?:账号标识|设备标识字段|待核实标识|专用标识) · /.test(i.kind);
const device=i=>/^(?:设备标识字段 · |待核实标识 · hdid$)/i.test(i.kind);
const retained=i=>i.deviceOptional===true&&i.action==='info';
const clue=i=>hidden(i)||network(i);
const reason=r=>r.errors?.[0]||r.items.find(i=>clue(i)&&i.action==='review')?.kind||r.items.find(i=>i.action==='review')?.kind||'请核对原件';
function deviceChoice(count,selected,rows){
 if(!count)return '';
 const grouped=rows.some(r=>r.items.some(i=>i.deviceOptional&&!device(i)));
 return '<label class="device-choice"><input type="checkbox" id="device-choice" aria-labelledby="device-label" aria-describedby="device-hint"'+(selected?' checked':'')+'>'+
  '<span><b id="device-label">删除可选设备标识（'+count+' 项）</b><small id="device-hint">'+
  (selected?'':'默认保留。')+'仅限通过安全检查的独立属性。'+(grouped?'同一记录内的个人信息一并处理。':'')+'</small></span>'+sym('devices')+'</label>';
}
function summary(){
 if(!result){start();return}
 const {rows,skipped,unavailable,cancelled}=result;
 const done=result.event==='done', ready=rows.filter(r=>r.status==='ready'||r.canClean), clean=rows.filter(r=>r.status==='cleaned');
 const partial=rows.filter(r=>r.status==='partial');
 const pending=rows.filter(isPending),same=rows.filter(r=>r.status==='unchanged').length;
 const failed=rows.filter(r=>r.status==='failed').length;
 const review=pending.filter(r=>r.status==='review'||r.status==='partial').length;
 const count=ready.reduce((n,r)=>n+r.items.filter(x=>x.action==='clean').length,0);
 const options=!done&&!cancelled&&Number.isSafeInteger(result.deviceCount)&&result.deviceCount>0?result.deviceCount:0;
 const choice=deviceChoice(options,result.includeDevices===true,rows);
 const kept=rows.reduce((n,r)=>n+r.items.filter(i=>retained(i)&&device(i)).length,0);
 const info=rows.reduce((n,r)=>n+r.items.filter(x=>x.action==='info'&&!retained(x)).length,0);
 const clues=rows.flatMap(r=>r.items.filter(i=>clue(i)&&i.action==='review')).sort((a,b)=>Number(hidden(b))-Number(hidden(a)));
 const identifierCount=clues.filter(hidden).length;
 const written=rows.filter(r=>r.dest).length;
 const attention=!!(pending.length||unavailable.length||cancelled||skipped);
 const items=ready.flatMap(r=>r.items.filter(i=>i.action==='clean'));
 const other=[unavailable.length?'无法访问 '+unavailable.length+' 处':'',info?info+' 条属性记录见详情':''].filter(Boolean).join(' · ');
 const addr=clues.length?clues.length+(identifierCount===clues.length?' 项隐藏标识':identifierCount?' 条标识与地址线索':' 条 IP / MAC 线索')+'待核对':attention?'文档属性与底层标识':kept?(done?'已保留 ':'本次保留 ')+kept+' 项设备标识':items.some(clue)?'含可移除的个人属性':'已查元数据中未发现待核对的身份或地址线索';
 const single=rows.length===1&&clues.length&&!cancelled;
 const previewClues=clues.slice(0,3).map(i=>pair(esc(hidden(i)?i.kind.split(' · ')[1]:i.kind),esc(i.value)).replace('class="line"','class="line preview"')).join('');
 const hint=(!single&&clues.length?'<div class="heading-note warn">'+clues.slice(0,3).map(i=>esc(i.kind)+'　'+esc(i.value)).join('<br>')+
  (clues.length>3?'<br>另有 '+(clues.length-3)+' 条线索':'')+'<br>保留原值，详情中可查看位置。</div>':'')+(other&&!single?small(other):'')+
  (skipped?'<div class="heading-note warn">本批未检查　'+esc(result.skipNote||skipped+' 份临时或其他格式的文件')+'</div>':'');
 let html='';
 if(!done&&count&&!cancelled){
  const title=rows.length===1?esc(rows[0].name):'已检测 '+rows.length+' 份文件';
  const labels=items.map(i=>i.kind==='文档属性'?i.where.split(' / ').at(-1):i.kind);
  const lines=Object.entries(labels.reduce((acc,k,i)=>{(acc[k]??=[]).push(items[i].value);return acc},Object.create(null)));
  const preview=lines.slice(0,4).map(([k,vs])=>pair(esc(k),vs.length>1?vs.length+' 项':esc(vs[0])).replace('class="line"','class="line preview"')).join('');
  html=box('发现 '+count+' 项可清理信息',rows.length===1?'只处理可安全移除的属性，保留正文和原件。':'已检查 '+rows.length+' 份文件，'+ready.length+' 份可执行清理。'+(same?same+' 份无需清理。':''),
   '<div class="paper">'+doc(title,addr,icon(rows[0].name))+preview+
   (lines.length>4?'<div class="path">其余 '+(lines.length-4)+' 类见检测详情</div>':'')+
   (pending.length?note(single?previewClues+'这些字段将保留，副本单独存放。':esc(pending[0].name)+' · '+esc(reason(pending[0]))+(pending.length>1?' 等 '+pending.length+' 份':'')+(failed?'，详见检测详情。':'，单独存放。')):'')+'</div>'+
   choice+buttons(act('go','一键清理','mainact','clear'))+small('先备份原件，清理后重新解码并逐页核对')+tools(link('details','检测详情'))+hint);
 }else{
  const cleared=clean.concat(partial).reduce((n,r)=>n+r.cleaned,0),pages=clean.reduce((n,r)=>n+r.pages,0);
  const issues=[review?review+' 份待复核':'',failed?failed+' 份未完成':''].filter(Boolean).join('，');
  let head=cancelled?'已取消':attention?(clean.length?clean.length+' 份通过，':'')+(issues||(unavailable.length?'部分路径无法访问':skipped+' 份未检查')):clean.length?'复检通过':'未发现可自动清理的属性';
  if(!done&&!cancelled&&!failed&&rows.length===1&&clues.length)head=addr;
  let sub=cleared?'通过复检的副本已清除 '+cleared+' 项属性。'+(attention?'未检查项和保留项见详情。':'未发现目标属性残留。'):cancelled?'已完成的文件已保留，其余文件未处理。':attention?(review?'需复核的文件保留原样。':failed?'未完成的文件请查看详情。':'只核对了可读取且支持的文件。'):addr+'。';
  if(choice&&!attention){
    head='发现 '+options+' 项可选设备标识';
    sub='勾选后可在副本中删除，原件保持不变。';
  }
  if(partial.length){
    if(rows.length===1)head='部分清理，仍需复核';
    sub='共清除 '+cleared+' 项属性。'+partial.length+' 份副本仍有保留项，已归入“待人工复核”。';
  }
  if(done&&rows.length===1&&rows[0].layoutOnly){
    head=rows[0].layout==='导出超时'?'版式核对超时':'版式核对未通过';
    sub='原件属性已检查，未保存清理结果。分类文件与原件相同。';
  }
  if(done&&written<rows.length)sub+=' 其中 '+(rows.length-written)+' 份未生成副本。';
  if(done&&cleared&&kept)sub+=' 按选择保留了 '+kept+' 项设备标识。';
  if(done&&written&&same)sub+=' '+same+' 份无需清理。';
  const pendingCard=single?'<div class="paper">'+doc(esc(rows[0].name),rows[0].errors?.length?esc(rows[0].errors[0]):'保留原值，详情中可查看字段位置',icon(rows[0].name))+previewClues+
   (clues.length>3?'<div class="path">另有 '+(clues.length-3)+' 条线索见详情</div>':'')+'</div>':
   (pending.length||unavailable.length)?'<div class="paper">'+(pending.length?doc(esc(pending[0].name),esc(reason(pending[0])),icon(pending[0].name)):note(esc(unavailable[0])))+'</div>':'';
  const checks=clean.length?'<div class="summ">'+good('解码复检通过')+good(pages+' 页版式一致')+'</div>':'';
  const action=done&&written?act('output',attention||!clean.length?'查看分类结果':'查看清理副本','mainact','folder'):!done&&attention&&!cancelled&&rows.length>failed?act('go','分类保存原件','mainact','folder'):act('again','选择其他文件');
  html='<div class="pane"><div class="inner">'+(attention?'<div class="notice">'+sym('info')+'</div>':clean.length?root.querySelector('#bp-done-art').innerHTML:'<div class="summ">'+good('已检查 '+rows.length+' 份文件')+'</div>')+
    '<h2 class="headline '+(attention?'warn':clean.length?'approved':'')+'">'+head+'</h2><p class="sub">'+sub+'</p>'+checks+pendingCard+hint+
    choice+buttons(action)+tools(link('details',review?'查看待复核项':done?'查看复检详情':'检测详情'),done&&result.backup?link('backup','查看原件备份'):!done&&!attention?link('go','分类保存原件'):'')+
    '</div></div>';
 }
 show('result',html);
}

function details(){
 const rows=[...result.rows].sort((a,b)=>Number(isPending(b))-Number(isPending(a)));
 show('details','<div class="reading"><h2 class="headline">'+(result.event==='done'?'复检详情':'检测详情')+'</h2>'+
 '<p class="sub">共 '+rows.length+' 份文件 · 报告含完整原值，请勿随标书提交。</p>'+
 (result.skipNote?note('本批未检查　'+esc(result.skipNote)):'')+(result.unavailable||[]).map(s=>note(esc(s))).join('')+
 rows.map(r=>'<details data-index="'+r.index+'" class="paper"><summary><span class="'+(isPending(r)?'warn':r.status==='cleaned'?'approved':'muted')+'">'+status[r.status]+'</span>'+esc(r.rel)+'</summary></details>').join('')+
 buttons(act('back','返回结果'),act('report','导出完整报告','fog'))+'</div>');
 const render=el=>{
  if(el.children.length>1)return;
  const r=result.rows[Number(el.dataset.index)];
  const priority=i=>hidden(i)&&i.action==='review'?-2:network(i)?-1:['review','clean','info'].indexOf(i.action);
  const list=[...r.items].sort((a,b)=>priority(a)-priority(b));
  const addressCount=list.filter(i=>network(i)&&i.action==='review').length;
  const clearedAddresses=list.filter(i=>network(i)&&i.action==='clean').length;
  const hiddenCount=list.filter(i=>hidden(i)&&i.action==='review').length;
  const removed=list.filter(i=>hidden(i)&&i.action==='clean').length;
  const incomplete=(r.errors?.length&&!r.layoutOnly)||r.status==='failed'||r.status==='cancelled';
  function describe(clean,review,kept,empty){
   return [clean?(r.cleaned?'已清理 ':r.status==='ready'||r.canClean?'可清理 ':'未清理 ')+clean+' 项':'',kept?'保留 '+kept+' 项':'',review?review+' 项待核对':''].filter(Boolean).join(' · ')||(incomplete?'未完整核实':empty);
  }
  const idStatus=describe(removed,hiddenCount,list.filter(i=>hidden(i)&&retained(i)).length,'未发现相关标识');
  const ipStatus=describe(clearedAddresses,addressCount,list.filter(i=>network(i)&&retained(i)).length,'未发现地址线索');
  function item(i,residual=false){
   const label=residual?'复检仍发现':i.action==='clean'?(r.cleaned?'已清理':r.status==='ready'||r.canClean?'可清理':'未清理'):i.action==='review'?'待核对':'保留';
   const statusLine=!residual&&i.action==='review'&&!i.reason?'':'<small class="'+(i.action==='review'||residual?'warn':'')+'">'+label+(i.reason?'　'+esc(i.reason):'')+'</small>';
   return '<div class="record"><b>'+esc(i.kind)+'</b><small>'+esc(i.where)+'</small><pre>'+esc(i.value)+'</pre>'+statusLine+'</div>';
  }
  el.insertAdjacentHTML('beforeend','<div>'+(r.errors||[]).map(x=>note(esc(x))).join('')+(r.layoutOnly?'<div class="path">以下为原件的检测结果。版式未通过核对，未保存清理后的副本。</div>':'')+(r.checks?.length?'<div class="checklist">'+lines(r.checks)+'</div>':'')+pair('userId / hdid 等标识',idStatus)+pair('IP / MAC',ipStatus)+
   (!r.checks?.length?pair('附件',String(r.attachments||0)+' 个 · 只读'):'')+(r.layout?pair('版式核对',esc(r.layout)+(r.pages?' · '+r.pages+' 页':'')):'')+
   (r.decodedLayers!==undefined?pair('编码属性',r.cleaned&&r.postDecodedLayers!==undefined?'已重新解码复检':incomplete?'未完整核实':r.decodedLayers?'已逐层解码':'已检查常见编码'):'')+
   (r.backup?pair('原件备份 · 勿提交',esc(r.backup)) + pair('备份校验','SHA-256 一致'):'')+
   (r.dest?pair('副本位置',esc(r.dest)):'')+(r.residual||[]).map(i=>item(i,true)).join('')+list.map(i=>item(i)).join('')+'</div>');
 };
 const els=screen.querySelectorAll('[data-index]');
 els.forEach(el=>el.ontoggle=()=>{if(el.open)render(el)});
 if(els.length){els[0].open=true;render(els[0])}
}
function message(head,body,action){
 show('message',box(head,esc(body),buttons(act(action||'back',result?'返回结果':'重新选择'))));
}
screen.addEventListener('change',ev=>{
 if(ev.target.id!=='device-choice'||stage!=='result'||working)return;
 working=true;
 tool.disabled=true;
 screen.querySelectorAll('input,button').forEach(el=>el.disabled=true);
 send('devices',{includeDevices:ev.target.checked});
});
root.addEventListener('click',ev=>{
 const btn=ev.target.closest('button[data-action]');if(!btn||btn.disabled)return;
 const k=btn.dataset.action;
 if(k==='skip'){finish?.();return}
 if(k==='cancel'){resetMotion();btn.disabled=true;btn.textContent='正在取消…';send('cancel');return}
 if(working)return;
 switch(k){
 case 'one':case 'many':send(k);break;
 case 'scope':scope();break;
 case 'go':busy('正在准备副本');send('clean');break;
 case 'again':send('reset');start();break;
 case 'back':summary();break;
 case 'details':details();break;
 case 'report':case 'output':case 'backup':send(k);break;
 }
});
document.addEventListener('keydown',e=>{if(e.key==='Escape'&&['details','scope','message'].includes(stage)){summary()}});
document.addEventListener('dragover',e=>{e.preventDefault();if(stage==='start')screen.querySelector('.landing')?.classList.add('drag')});
document.addEventListener('dragleave',e=>{if(!root.contains(e.relatedTarget))screen.querySelector('.landing')?.classList.remove('drag')});
document.addEventListener('drop',e=>{
 e.preventDefault();if(stage!=='start')return;
 screen.querySelector('.landing')?.classList.remove('drag');
 const files=Array.from(e.dataTransfer.files);
 if(!files.length)return;
 try{bridge.postMessageWithAdditionalObjects({cmd:'drop'},files)}
 catch{message('未能读取拖入的文件','请使用“选择文件”或“选择文件夹”导入。')}
});
bridge.addEventListener('message',e=>{
 const m=e.data;
 if(m.event==='progress'){progress(m);return}
 if(m.event==='scanned'||m.event==='done'){complete(m);return}
 if(m.event==='selection'){
  // The engine recomputes the whole plan. Never promote a read-only item in the view.
  const previous=screen.querySelector('#device-choice:disabled');
  if(!previous||stage!=='result'||!working)return;
  const top=previous.getBoundingClientRect().top;
  working=false;result=m;summary();
  screen.querySelector('.pane').classList.add('selection');
  const current=screen.querySelector('#device-choice');
  if(current){
   current.focus({preventScroll:true});
   window.scrollBy(0,current.getBoundingClientRect().top-top);
  }
  return;
 }
 resetMotion();working=false;
 switch(m.event){
 case 'ready':catalog=m.catalog||[];start();break;
 case 'resume':summary();break;
 case 'error':message('操作未完成',m.message);break;
 case 'exported':message('报告已保存',m.path);break;
 }
});
show('boot',box('正在准备检查','正在启动本机文档组件…'));
send('ready');
})();
