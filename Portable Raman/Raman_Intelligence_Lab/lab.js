"use strict";
const $=s=>document.querySelector(s), $$=s=>[...document.querySelectorAll(s)];
const paths={
 parent:"M21 18H8a2 2 0 0 1-2-2V4M1 9l5-5 5 5",
 search:"M20 20l-5-5M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0",
 folders:"M2 7V4h8l2 2h8M3 10h19l-2 10H2V8h9l2 2",up:"M6 15l6-6 6 6",downsort:"M6 9l6 6 6-6",
 spectrum:"M2 15h4l2-7 3 12 3-17 3 15 2-7 2 4h1",
 train:"M3 4h18v14H3z M6 14l4-4 3 2 5-5 M8 21h8 M12 18v3",
 bench:"M3 20h18M5 16v-6h3v6zM11 16V4h3v12zM17 16V8h3v8z",
 predict:"M12 2v4m0 12v4M2 12h4m12 0h4M20 12a8 8 0 1 1-16 0 8 8 0 0 1 16 0M14 12a2 2 0 1 1-4 0 2 2 0 0 1 4 0",
 code:"M7 6l-5 6 5 6M17 6l5 6-5 6M14 3l-4 18",
 runs:"M3 12a9 9 0 1 0 3-6.7L3 8m0-5v5h5m4-1v6l4 2",
 folder:"M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z M3 10h18",
 db:"M3 6c0-5 18-5 18 0s-18 5-18 0v12c0 5 18 5 18 0V6M3 12c0 5 18 5 18 0",
 down:"M4 15v5h16v-5M12 3v12m-5-5 5 5 5-5",x:"M6 6l12 12M6 18 18 6",prev:"m14 6-6 6 6 6",next:"m10 6 6 6-6 6",
 play:"M6 4v16l13-8z",check:"M4 12l5 5L20 5",refresh:"M20 9a8 8 0 1 0-1 8M20 4v5h-5",plus:"M3 12h18M12 3v18",map:"M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
 file:"M5 3h10l4 4v14H5z M14 3v5h5 M8 12h8m-8 4h6",copy:"M8 8h13v13H8z M4 16H3V3h13v1"
};
function icon(k){return `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="${paths[k]}"/></svg>`}
const esc=v=>String(v??"").replace(/[&<>"']/g,ch=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[ch]);
const num=n=>n==null?"—":Number(n).toLocaleString("en-US",{maximumFractionDigits:2}), fix=(v,n=2)=>v==null||!Number.isFinite(+v)?"—":Number(v).toFixed(n),pct=v=>v==null?"—":fix(v*100)+"%";
const dt=v=>new Date(v).toLocaleString("en-US",{year:"numeric",month:"short",day:"numeric",hour:"numeric",minute:"2-digit",second:"2-digit"});
const names={R6G:"R6G",Methylene_Blue:"MB",DI_Water:"DI water",Unknown:"Unknown"};
const tags={spectrum:"Spectrum",train:"Training",bench:"Benchmark",predict:"Prediction",code:"Python",runs:"Run history"};
const fmtName=r=>r?.training?`${names[r.label]} · Grid ${r.id.slice(-2)}`:r?.id||"";
function btn(a,text,ic="",cl="",extra=""){return `<button type="button" data-act="${a}" class="${cl}" ${extra}>${ic?icon(ic):""}${text}</button>`}
function head(t,sub,controls=""){return `<div class="head"><div><h1>${t}</h1><p class="sub">${sub}</p></div><div class="actions">${controls}</div></div>`}
function panel(t,actions,body,style="body"){return `<section class="panel"><div class="panel-head"><h2>${t}</h2>${actions||""}</div><div class="${style}">${body}</div></section>`}
function badge(t,cl=""){return `<span class="badge ${cl}">${esc(t)}</span>`}
function tabs(key,options,selected){return `<div class="tabs">${Object.entries(options).map(([v,t])=>btn(key,t,"","",`data-k="${v}" aria-pressed="${v===String(selected)}"`)).join("")}</div>`}
function stats(p){return `<div class="stat-row">${p.map(([k,v])=>`<div><span class="micro muted">${k}</span><b>${v}</b></div>`).join("")}</div>`}
const option=(k,name,v)=>`<option value="${esc(k)}" ${String(k)===String(v)?"selected":""}>${esc(name)}</option>`;
function legend(p){return `<div class="legend">${p.map(([n,c])=>`<span><i class="key" style="background:${c}"></i>${esc(n)}</span>`).join("")}</div>`}
const S={page:"spectrum",cat:[],index:0,point:1,stage:"normalized",map:null,spec:null,sel:[],runs:[],job:null,active:null,review:null,prediction:null,baseline:null,config:{},mode:"review",model:"cnn",epochView:"loss",split:"holdout",chosenModel:0,code:"review",sample:0,runDetail:null,prPoint:1};
const main=$("#main"), modal=$("#modal");let noticeTimer, sequence=0;
function notify(txt){$("#toast").textContent=txt;clearTimeout(noticeTimer);noticeTimer=setTimeout(()=>$("#toast").textContent="",5000)}
async function api(path,params){
 const r=await fetch("/api/"+path,params?{method:"POST",headers:{"Content-Type":"application/json","X-Raman-Lab":"1"},body:JSON.stringify(params)}:{cache:"no-store"});
 const data=await r.json();if(!r.ok)throw Error(data.error||"Service unavailable");return data;
}
function download(name,text,mime="text/csv;charset=utf-8"){
 const blob=new Blob([text],{type:mime}),a=document.createElement("a");
 a.href=URL.createObjectURL(blob);a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);
}
function csv(name,rows){
 if(!rows.length)return notify("No rows to export.");
 const cell=v=>{if(v==null)return "";const txt=String(v);return '"'+((typeof v==="string"&&/^[=+@-]/.test(txt))?"'":"")+txt.replaceAll('"','""')+'"'};
 const keys=Object.keys(rows[0]);download(name,[keys,...rows.map(o=>keys.map(k=>o[k]))].map(a=>a.map(cell).join(",")).join("\r\n"));
}
function dialog(t,html,foot,compact=false){
 modal.className=compact?"compact":"";
 modal.innerHTML=`<div class="panel-head"><h2 id="dialog-heading">${t}</h2>${btn("close","","x","flat",'aria-label="Close"')}</div><div class="body">${html}</div><div class="footline between">${foot}</div>`;
 if(!modal.open)modal.showModal();
}
function catalogStats(){
 const grids=S.cat.filter(a=>a.training);
 $("#database").innerHTML=`${icon("db")}${num(grids.reduce((n,a)=>n+a.points,0))} spectra <span>·</span> ${grids.length} grids`;
}
let picked=[],multi=false,libraryScope="all",orderAsc=true;
const scopeNames={all:"All scans",Database:"Data_Base",R6G:"R6G",Methylene_Blue:"Methylene Blue",DI_Water:"DI water",Sessions:"Sessions"};
async function fetchScans(){
 const list=await api("catalog"),key=S.cat[S.index]?.id;
 S.cat=list;S.index=Math.max(0,list.findIndex(r=>r.id===key));catalogStats();
 return list;
}
async function choose(many,scope="all"){
 const list=await fetchScans();
 multi=many;orderAsc=true;libraryScope=scope;
 picked=many?S.sel.map(s=>s.session_id).filter(id=>list.some(r=>r.id===id&&r.eligible)):[list[S.index]?.id].filter(Boolean);
 dialog(many?"Choose scans for prediction":"Browse scans",
 `<div class="browser-files">
 <div class="locations">
  <label for="collection">Collection</label><select id="collection"><option value="all">All local scans</option><option value="Database">Data_Base</option><option value="Sessions">Sessions</option></select>
  <label for="folder-path">Path</label><select id="folder-path"></select>
 </div>
 <div class="file-manager">
  <div class="file-actions">
   ${btn("parent","Up one folder","parent","flat tiny")}
   ${btn("reload-list","Refresh list","refresh","flat tiny")}
   <label class="filter">${icon("search")}<input type="search" id="find" placeholder="Filter folders" aria-label="Search scan folders"></label>
   <span id="folder-count" class="micro"></span>
  </div>
  <div id="file-list"></div>
  <nav aria-label="Scan folders" id="scope"></nav>
 </div>
 ${many?'<div class="micro mt">Prediction requires calibrated High 300 ms scans with matched dark frames.</div>':""}
 </div>`,
 `<span class="muted small" role="status" id="picked"></span><div class="actions">${many?btn("clear-scans","Clear all","","flat"):""}${btn("close","Cancel")}${btn("accept",many?"Use scans":"Open scan","","primary")}</div>`);
 fillLibrary();$("#find").focus();
}
function changeFolder(scope){
 libraryScope=scope;$("#find").value="";fillLibrary();
}
function renderLocation(){
 const db=libraryScope==="Database"||Object.hasOwn(names,libraryScope);
 $("#collection").value=db?"Database":libraryScope;
 const paths=db?{Database:"/",R6G:"/R6G/",Methylene_Blue:"/Methylene_Blue/",DI_Water:"/DI_Water/"}:
  libraryScope==="Sessions"?{Sessions:"/"}:{all:"/",Database:"/Data_Base/",Sessions:"/sessions/"};
 const pathSelect=$("#folder-path");
 pathSelect.innerHTML=Object.entries(paths).map(([id,path])=>option(id,path,libraryScope)).join("");
 pathSelect.disabled=libraryScope==="Sessions";
 $('#modal [data-act="parent"]').disabled=libraryScope==="all";
}
async function reloadFolders(){
 const list=await fetchScans();
 if(!modal.open||!$("#file-list"))return;
 picked=picked.filter(id=>list.some(r=>r.id===id&&(!multi||r.eligible)));
 fillLibrary();
}
function fillLibrary(){
 renderLocation();
 const inFolder=(r,k)=>k==="all"||r.source===k||r.label===k;
 $("#scope").innerHTML='<h3>Quick access</h3>'+Object.entries(scopeNames).map(([k,t])=>{
   const group=k in names;
   return btn("scope",esc(t),k==="all"?"folders":k==="Database"?"db":"folder",group?"flat subfolder":"flat",`data-k="${k}" aria-pressed="${libraryScope===k}"`)
 }).join("");
 const q=$("#find").value.toLowerCase().trim();
 const list=S.cat.map((r,i)=>[r,i]).filter(([r])=>inFolder(r,libraryScope)&&(r.id+" "+fmtName(r)).toLowerCase().includes(q))
  .sort(([a],[b])=>(orderAsc?1:-1)*a.id.localeCompare(b.id,"en",{numeric:true}));
 $("#folder-count").textContent=`${list.length} folder${list.length===1?"":"s"}`;
 const tb=list.map(([r,i])=>{
  const dis=multi&&!r.eligible,checked=picked.includes(r.id);
  return `<tr ${dis?"":'data-act="select-file"'} data-i="${i}" class="${checked?"selected":""}"><td><input type="${multi?"checkbox":"radio"}" name="folder" ${checked?"checked":""} ${dis?"disabled":""} aria-label="${esc(r.id)}"></td>
  <td class="folder-cell"><div class="folder-item">${icon("folder")}<span>${esc(r.id).replace(/_(?=\d{4}_\d{2}_\d{2}_\d{2}$)/,'_<wbr>')}</span></div></td>
  <td class="num">${r.points}</td><td class="num">${r.integration_ms} ms</td><td>${badge(dis?"View only":r.training?"Training set":"Session",dis?"flag":"")}</td></tr>`
 }).join("");
 $("#file-list").innerHTML=`<div class="tablebox"><table><thead><tr><th></th><th aria-sort="${orderAsc?"ascending":"descending"}">${btn("sort-files","Name",orderAsc?"up":"downsort","flat sort")}</th><th class="num">Points</th><th class="num">Time</th><th>Source</th></tr></thead><tbody>${tb}</tbody></table>${list.length?"":'<div class="empty">No matching folders</div>'}</div>`;
 const shown=picked.map(id=>fmtName(S.cat.find(r=>r.id===id)));
 const valid=multi || list.some(([r])=>r.id===picked[0]);
 $("#picked").textContent=multi?`${picked.length}/3 selected${shown.length?"  ·  "+shown.join(", "):""}`:valid?shown[0]:"Select a scan";
 $('#modal [data-act="accept"]').disabled=!picked.length||!valid;
}
function pickFile(i){
 const r=S.cat[i],box=$("#file-list .tablebox"),pos=box.scrollTop,left=box.scrollLeft;
 const full=multi&&!picked.includes(r.id)&&picked.length===3;
 if(!multi)picked=[r.id];else if(picked.includes(r.id))picked=picked.filter(id=>id!==r.id);else if(!full)picked.push(r.id);
 fillLibrary();const next=$("#file-list .tablebox");next.scrollTop=pos;next.scrollLeft=left;
 if(full)$("#picked").textContent="Deselect a scan first";
}
function useFiles(){
 modal.close();if(multi){S.sel=picked.map(id=>S.sel.find(s=>s.session_id===id)||{session_id:id,truth:S.cat.find(r=>r.id===id).label});S.prediction=null;S.sample=0;S.prPoint=1;render()}
 else inspect(picked[0],1)
}
function inspect(id,p){let i=S.cat.findIndex(s=>s.id===id);if(i===-1)return notify("The original scan is no longer available.");S.index=i;S.point=p;go("spectrum")}
function go(p){if(location.hash==="#"+p)render();else location.hash=p}
function setPoint(p){const r=S.cat[S.index];if(!r)return;S.point=Math.max(1,Math.min(r.points,Math.round(+p||1)));showSpectrum()}
async function showSpectrum(){
 const rec=S.cat[S.index];if(!rec){main.innerHTML=head("Spectrum explorer","No completed scans were found.",btn("refresh","Refresh","refresh"));return}
 const ticket=++sequence,url=encodeURIComponent(rec.id),n=S.point;
 const same=S.map?.session===rec.id;
 if(!same||!$("#spec-plot"))main.innerHTML=head("Spectrum explorer","Measured Raman spectra and scan positions.")+'<div class="panel busy">Reading scan…</div>';
 try{
 const [spec,map]=await Promise.all([api("spectrum?session="+url+"&point="+n),same?S.map:api("mapping?session="+url)]);
 if(ticket!==sequence||S.page!=="spectrum")return;S.spec=spec;S.map=map;
 if(!spec.grid.length&&["normalized","baseline_corrected"].includes(S.stage))S.stage="corrected";
 drawSpectrum();
 }catch(e){if(ticket===sequence)main.innerHTML=head("Spectrum explorer","Select a different scan or check its files.",btn("browse","Browse scans","folder","primary"))+`<div class="warning">${esc(e.message)}</div>`}
}
const stageNames={raw:"Raw",dark:"Dark",corrected:"Dark removed",baseline_corrected:"Baseline corrected",normalized:"Normalized"};
function drawSpectrum(){
 const r=S.cat[S.index],sp=S.spec,m=sp.metadata,map=S.map,n=m.point;
 const stage=S.stage,model=["normalized","baseline_corrected"].includes(stage),y=sp[stage],x=model?sp.grid:sp.x;
 const mm=a=>fix(a,4)+" mm",vals=map.points.map(p=>p.maximum);
 const peak=Array.isArray(m.peaks)?m.peaks.filter(k=>k.shift!=null).sort((a,b)=>b.height-a.height):[];
 const annotation=map.replacements?`<div class="warning mt">${map.replacements} measurements were reacquired at different locations. Diamonds show their recorded positions.</div>`:"";
 const folder=r.source==="Sessions"?["sessions"]:(r.label==="Unknown"?["Data_Base"]:["Data_Base",r.label]);
 const relative=[...folder,r.id].join("/");
 const files=`<h1 class="sr">Spectrum explorer</h1>
 <div class="scan-tools">
  <span class="field-label">Collection</span>
  <button type="button" class="collection-field" data-act="directory" data-k="${esc(r.source)}" aria-label="Browse ${esc(folder[0])}">
    ${icon(r.source==="Sessions"?"folders":"db")}<span>${esc(folder[0])}</span>
    <span class="collection-info">${r.training?"Training data":r.source==="Sessions"?"Local sessions":"Local database"}</span>${icon("search")}
  </button>
  ${btn("browse","Browse scans","folder","primary",'aria-label="Browse scans" title="Browse scans"')}
  <span class="field-label">Path</span>
  <div class="path" title="${esc(relative)}">
    <span class="slash">/</span>${folder.length>1?btn("directory",esc(r.label),"","flat crumb",`data-k="${esc(r.label)}"`)+'<span class="slash">/</span>':""}
    <span class="filename${r.training?" long-id":""}">${esc(r.id)}/</span>${r.training?`<span class="filename compact-id">Grid ${esc(r.id.slice(-2))}</span>`:""}${btn("copy-path","","copy","flat tiny", 'aria-label="Copy relative path" title="Copy relative path"')}
  </div>
  ${btn("export-spectrum","Export CSV","down","",'aria-label="Export CSV" title="Export CSV"')}
 </div>`;
 const control=`<div class="pager"><label for="point">Point</label>${btn("prev","","prev","",`aria-label="Previous point" ${n===1?"disabled":""}`)}<input id="point" type="number" min="1" max="${r.points}" value="${n}"><span class="small">/ ${r.points}</span>${btn("next","","next","",`aria-label="Next point" ${n===r.points?"disabled":""}`)}</div>`;
 const stages=sp.grid.length?stageNames:{raw:"Raw",dark:"Dark",corrected:"Dark removed"};
 const power=String(r.power||"").toLowerCase();
 const spectrum=panel(`Raman spectrum <span class="params">${esc(power.charAt(0).toUpperCase()+power.slice(1))} · ${r.integration_ms} ms</span>`,control,
 `<div class="plotbody">${tabs("stage",stages,stage)}<div class="chart" id="spec-plot"></div></div>
 <div class="footline">${stats([["X position",mm(m.x)],["Y position",mm(m.y)],["Z position",mm(m.z)],["Raw maximum",num(m.maximum)]])}</div>`,"");
 const heat=panel("Scan map",badge(`${map.nx||1} × ${map.ny||1}`),
 `<div class="plotbody"><div class="map-caption">Maximum raw counts per point</div><div class="map" id="map-plot"></div>
 <div class="mapkey">${num(Math.min(...vals))}<i class="ramp"></i>${num(Math.max(...vals))}</div></div>
 <div class="footline between"><span>Point ${n}</span>${badge(m.replacement?"Reacquired":`${num(map.points.length)} measurements`,m.replacement?"flag":"")}</div>`,"");
 const peaks=peak.length?`<div class="tablebox"><table><thead><tr><th>Shift (cm⁻¹)</th><th>Height</th><th>Area</th></tr></thead><tbody>${peak.slice(0,6).map(p=>`<tr><td>${fix(p.shift)}</td><td>${num(p.height)}</td><td>${num(p.area)}</td></tr>`).join("")}</tbody></table></div>`:'<p class="body small muted">No supported peaks at this position.</p>';
 const details=[["Acquired",dt(m.utc)],["Power and integration",`${power.charAt(0).toUpperCase()+power.slice(1)} · ${r.integration_ms} ms`],["Calibration offset",fix(m.shift_offset_cm_1,3)+" cm⁻¹"],["Detector samples",num(sp.raw.length)],["Model input",sp.grid.length?num(sp.grid.length)+" bins · 330–3,200 cm⁻¹":"Unavailable"],["Matched dark",m.replacement?"Reacquired reference":"Scan reference"]];
 const meta=`<dl class="metadata">${r.training?`<div class="compact-id"><dt>Folder</dt><dd class="name">${esc(r.id)}</dd></div>`:""}${details.map(([k,v])=>`<div><dt>${k}</dt><dd>${v}</dd></div>`).join("")}</dl>`;
 main.innerHTML=files+`<div class="grid spectra">${spectrum}${heat}</div>${annotation}${m.reason?'<div class="warning mt">'+esc(m.reason)+'</div>':""}
 <div class="grid below">${panel("Recorded peaks",badge(peak.length+" detected"),peaks,"")}${panel(`Acquisition details${r.calibrated?badge("Calibrated","on"):""}`,btn("to-predict","Use for prediction","predict","flat tiny",r.eligible?"":"disabled"),meta,"")}</div>`;
 $('[data-act="copy-path"]').dataset.path=relative;
 linePlot($("#spec-plot"),{series:[{name:stageNames[stage],x,y,color:"#006eac"}],xlabel:"Raman shift (cm⁻¹)",ylabel:stage==="normalized"?"Relative intensity":"Counts",fill:true,peaks:stage!=="dark"});
 scanMap($("#map-plot"),map,n,setPoint);
}
function exportSpectrum(){
 const sp=S.spec,m=sp.metadata,k=S.stage,x=["normalized","baseline_corrected"].includes(k)?sp.grid:sp.x;
 csv(`${S.cat[S.index].id}_point_${m.point}_${k}.csv`,x.map((v,i)=>({session:m.session,point:m.point,x_mm:m.x,y_mm:m.y,z_mm:m.z,shift_cm_1:v,[k]:sp[k][i]})));
}
function stamp(s){return s?dt(s.started):"Saved run 01"}
function isMatch(j){let v=j?.result,r=S.ref;return !!(v&&r&&v.action==="review"&&v.message===r.review&&v.analysis_text===r.analysis&&v.baseline_text===r.baseline)}
function statusBadge(s){return badge(String(s).slice(0,1).toUpperCase()+String(s).slice(1),s==="completed"?"on":s==="running"?"blue":"flag")}
function engine(active){
 S.active=active;
 $("#engine").innerHTML=`<i class="dot on"></i>${active?"Job running":"Local engine"}`;
 $("#jobs").title=active?"View job":"View run history";
}
function jobBox(j){
 if(!j)return "";
 const pcs=j.progress||[],step=pcs.at(-1)?.split("\n").at(-1)||"Preparing the local worker…";
 return `<div class="panel body mb"><div class="between"><b>${esc(j.action.toUpperCase())} · ${j.id.slice(0,8)}</b>${statusBadge(j.status)}</div>${j.status==="running"?`<div class="progress"><i style="width:${Math.min(96,5+90*pcs.length/(j.action==="predict"?5:9))}%"></i></div><div class="small">${esc(step)}</div>`:""}${j.error?`<div class="warning mt">${esc(j.error)}</div>`:""}</div>`;
}
async function refreshJobs(){
 S.runs=await api("runs");S.active=S.runs.find(j=>j.status==="running")?.id||null;engine(S.active);
}
let polling=false;
async function watch(id){
 if(polling)return;
 polling=true;
 try{
  do{
   let j=await api("runs/"+id);S.job=j;const i=S.runs.findIndex(p=>p.id===id);
   if(i<0)S.runs.unshift(j);else S.runs[i]=j;
   if(j.status!=="running"){
    engine(null);await refreshJobs();
    if(j.status==="completed"){
     if(j.action!=="predict"){S.review=j;S.split="holdout";S.chosenModel=0}
     else {S.prediction=j;S.sample=0;S.prPoint=1}
     notify(`${j.action==="predict"?"Prediction":j.action==="review"?"Review":"Candidate training"} completed. Results saved in Run history.`);
    }else notify(j.error||"Job failed.");
    if(S.page==="runs"&&(!S.runDetail||S.runDetail.id===id||S.runDetail.action==="review"))S.runDetail=j;
    if(S.page!=="spectrum")render();break;
   }
   if($("#active-job"))$("#active-job").innerHTML=jobBox(j);
   await new Promise(resolve=>setTimeout(resolve,1800));
  }while(true)
 }catch(e){notify(e.message+" Check Run history.")}finally{polling=false}
}
async function submit(payload){
 if(S.active)return notify("One analysis is already running. See Run history.");
 const j=await api("runs",payload);engine(j.id);S.job=j;S.runs.unshift(j);S.runDetail=null;render();watch(j.id)
}
function activeBlock(){return `<div id="active-job">${S.job&&(S.job.status==="running"||S.job.status==="failed"&&((S.job.action==="predict")===(S.page==="predict")))?jobBox(S.job):""}</div>`}
async function render(){
 ++sequence;S.page=Object.hasOwn(tags,location.hash.slice(1))?location.hash.slice(1):"spectrum";
 document.title=`${tags[S.page]} · Raman Intelligence Lab`;
 $$("#nav a").forEach(a=>{if(a.hash===`#${S.page}`)a.setAttribute("aria-current","page");else a.removeAttribute("aria-current")});
 if(S.page==="spectrum")return showSpectrum();
 ({train:trainingPage,bench:benchmarkPage,predict:predictPage,code:pythonPage,runs:runsPage})[S.page]();
}
async function init(){
 $("#nav").innerHTML=Object.entries(tags).map(([id,t])=>`<a href="#${id}">${t}</a>`).join("");
 try{
  const [cat,h,ref,runs]=await Promise.all(["catalog","history","reference","runs"].map(k=>api(k)));
  Object.assign(S,{cat,h,ref,runs});catalogStats();
  const review=runs.find(j=>j.action==="review"&&j.status==="completed");
  if(review)S.review=await api("runs/"+review.id);
  S.job=runs.find(j=>j.status==="running")||null;engine(S.job?.id||null);
  if(S.active)watch(S.active);
  S.sel=cat.filter(c=>c.training&&c.split==="test").slice(0,3).map(c=>({session_id:c.id,truth:c.label}));
  await render();
 }catch(e){$("#engine").textContent="Offline";main.innerHTML=`<div class="warning">${esc(e.message)}</div><div class="mt">${btn("refresh","Retry","refresh")}</div>`}
}
document.addEventListener("click",async e=>{
 let b=e.target.closest("[data-act]");if(!b||b.disabled)return;let a=b.dataset.act,k=b.dataset.k,i=+b.dataset.i;
 try{
 switch(a){
  case "refresh":return location.reload();
  case "close":return modal.close();
  case "browse":return await choose(false);
  case "multi":return await choose(true);
  case "scope":return changeFolder(k);
  case "parent":return changeFolder(Object.hasOwn(names,libraryScope)?"Database":"all");
  case "reload-list":return await reloadFolders();
  case "sort-files":orderAsc=!orderAsc;return fillLibrary();
  case "directory":return await choose(false,k);
  case "copy-path":await navigator.clipboard.writeText(b.dataset.path);return notify("Relative path copied.");
  case "clear-scans":picked=[];return fillLibrary();
  case "select-file":return pickFile(i);
  case "accept":return useFiles();
  case "next":return setPoint(S.point+1);
  case "prev":return setPoint(S.point-1);
  case "stage":S.stage=k;return drawSpectrum();
  case "export-spectrum":return exportSpectrum();
  case "open-runs":S.runDetail=null;await refreshJobs();return go("runs");
  case "to-predict":{let r=S.cat[S.index];S.sel=[{session_id:r.id,truth:r.label}];S.prediction=null;S.sample=0;S.prPoint=1;return go("predict")}
  default:await pageAction(a,k,i,b);
 }
 }catch(err){notify(err.message)}
});
document.addEventListener("input",e=>{if(e.target.id==="find")fillLibrary();if(e.target.dataset.cfg)S.config[e.target.dataset.cfg]=e.target.value});
document.addEventListener("change",e=>{const t=e.target;if(t.id==="point")setPoint(t.value);else if(t.id==="collection"||t.id==="folder-path")changeFolder(t.value);else pageChange(t)});
window.addEventListener("hashchange",()=>{if(modal.open)modal.close();window.scrollTo(0,0);render()});
init();
