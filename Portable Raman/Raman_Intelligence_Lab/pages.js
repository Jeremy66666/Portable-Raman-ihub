"use strict";
const titles={pca_svm:"PCA-SVM",cnn:"CNN",transformer:"Transformer",baseline_svm:"PCA-SVM",baseline_deepcnn:"DeepCNN",baseline_transformer:"RamanFormer"};
const defaults={normalization:"minmax",split:"original",seed:42,pca_components:20,kernel:"rbf",svm_c:"auto",gamma:"auto",cnn_epochs:30,cnn_lr:.0007,cnn_batch:64,transformer_epochs:30,transformer_lr:.0007,transformer_batch:64,water_quantile:.99,dye_similarity:"auto"};
const settingsGroups=[
 ["Preprocessing & split",[["normalization","Scaling",["minmax","l2"]],["split","Grid split",["original","seeded","swap"]],["seed","Random seed",0,2147483647,1]]],
 ["PCA-SVM",[["pca_components","Components",2,128,1],["kernel","Kernel",["rbf","linear"]],["svm_c","C (auto or value)"],["gamma","Gamma (auto, scale or value)"]]],
 ...["cnn","transformer"].map(m=>[m==="cnn"?"CNN":"Transformer",[[m+"_epochs","Epochs",1,100,1],[m+"_lr","Learning rate",.000001,.01,"any"],[m+"_batch","Batch size",[16,32,64,128]]]]),
 ["Quality control",[["water_quantile","Water quantile",.9,1,.001],["dye_similarity","Dye similarity (auto or value)"]]]
];
function settingsMarkup(){
 return settingsGroups.map(([title,fields])=>`<details><summary>${title}</summary><div class="two">${fields.map(([k,n,v,max,step])=>{
 let val=S.config[k]??defaults[k];
 return `<label>${n}${Array.isArray(v)?`<select data-cfg="${k}">${v.map(x=>option(x,x,val)).join("")}</select>`:`<input data-cfg="${k}" value="${esc(val)}" ${v!==undefined?`type="number" min="${v}" max="${max}" step="${step}"`:'type="text" maxlength="20"'} required>`}</label>`}).join("")}</div></details>`).join("")+btn("reset-params","Reset defaults","refresh","flat");
}
function progressSteps(){return '<div class="stepper">'+["Matched dark","Preprocessing","Grid split","Model selection","Holdout","Full refit"].map(x=>`<span>${x}</span>`).join("")+'</div>'}
function runName(j){return j?`${j.action==="retrain"?"Candidate":"Review"} · ${j.id.slice(0,8)}`:"Release · Run 01"}
function trainingPage(){
 const j=S.review,r=j?.result,hist=r?.history||S.h.selection,t=hist[S.model],svm=S.model==="pca_svm",fit=S.mode==="retrain";
 const src=r?.report||S.h;
 const rail=panel("Run setup","",`<div class="gap">${tabs("mode",{review:"Review",retrain:"Retrain"},S.mode)}
 <div class="small muted">${fit?"Train three new V2.2 candidates. Existing weights and baselines stay fixed.":"Check all 6,000 spectra with the saved models."}</div>
 <div><h3>Training set</h3><div class="micro">15 grids · High · 300 ms</div></div>
 ${Object.values(names).slice(0,3).map(name=>`<div class="between small"><span>${name}</span><b>2,000</b></div>`).join("")}
 <div class="small"><div style="display:flex;gap:2px;height:7px;margin:2px 0 8px"><i style="background:#006fa6;width:60%"></i><i style="background:#059e91;width:20%"></i><i style="background:#697c9d;width:20%"></i></div>
 ${legend([["Train 3,600","#006fa6"],["Validation 1,200","#059e91"],["Test 1,200","#697c9d"]])}</div>
 ${fit?`<div id="params">${settingsMarkup()}</div>`:""}
 ${btn("start-train",fit?"Train candidate":"Run review","play","primary",S.active?"disabled":"")}</div>`);
 const control=tabs("model",{pca_svm:"PCA-SVM",cnn:"CNN",transformer:"Transformer"},S.model);
 const histHead=`<div class="between mb">${control}${!svm?tabs("epoch-view",{loss:"Loss",f1:"Macro F1"},S.epochView):""}</div>`;
 let body;
 if(svm)body=`<div class="tablebox"><table><thead><tr><th>C</th><th>Gamma</th><th>Validation F1</th><th>Selection</th></tr></thead><tbody>${t.history.map(v=>{
 const chosen=v.params.C===t.selected.C&&v.params.gamma===t.selected.gamma;
 return `<tr class="${chosen?"selected":""}"><td>${esc(v.params.C)}</td><td>${esc(v.params.gamma??"—")}</td><td>${fix(v.macro_f1,4)}</td><td>${chosen?badge("Selected","blue"):""}</td></tr>`}).join("")}</tbody></table></div>`;
 else {const chosen=t.history.find(row=>row.epoch===t.selected_epoch)||t.history[0];body=`<div id="learn-plot" class="chart"></div><div class="between mb">${legend(S.epochView==="loss"?[["Training","#006fa6"],["Validation","#028779"]]:[["Validation","#006fa6"]])}${badge("Selected epoch "+t.selected_epoch,"blue")}</div>`+stats([["Epochs evaluated",t.history.length],["Selected loss",Number(chosen.val_loss).toPrecision(4)],["Validation F1",fix(chosen.val_macro_f1,4)]])}
 const text=isMatch(j)?badge("Matches iHub 07","on"):badge(j?.action==="retrain"?"Candidate only":"Recorded metrics","blue");
 const summary=panel("Evaluation",text,`<div class="gap">${stats(Object.entries(src.holdout.classifiers).map(([m,v])=>[titles[m],pct(v.accuracy)]))}<div class="small muted">Raw accuracy on 1,200 retrospectively held-out spectra.</div>${r?`<details><summary>Review details</summary><pre>${esc(r.message)}</pre></details>`:""}<div class="between">${btn("bench-link","View benchmark","bench","tiny")}${btn("to-code","Python recipe","code","tiny")}</div></div>`);
 main.innerHTML=head("Training studio","Review V2.2 or train a separate candidate.",btn("open-runs","Run history","runs"))+activeBlock()+`<div class="bar">${progressSteps()}</div><div class="grid train">${rail}<div class="stack">${panel("Model selection",badge(runName(j)),histHead+body)}${summary}</div></div>`;
 if(!svm){
 const ln=(name,key,color)=>({name,x:t.history.map(a=>a.epoch),y:t.history.map(a=>a[key]),color});
 linePlot($("#learn-plot"),{series:S.epochView==="loss"?[ln("Training","train_loss","#006fa6"),ln("Validation","val_loss","#028779")]:[ln("Validation","val_macro_f1","#006fa6")],xlabel:"Epoch",ylabel:S.epochView==="loss"?"Loss · log scale":"Macro F1",selected:t.selected_epoch,log:S.epochView==="loss"});
 }
}
function modelRows(){
 const s=S.split,r=S.review?.result,active=r?.report||S.h;
 const control=s==="holdout"?active.baseline.holdout:S.h.baseline[s];
 return Object.entries(titles).map(([k,title],i)=>{
 const isBase=i>=3,o=isBase?control[["pca_svm","deepcnn","ramanformer"][i-3]]:active[s].classifiers[k];
 const mat=o?.confusion||o?.confusion_matrix;
 if(!mat)return null;
 const p=mat.map((r,i)=>r[i]/(mat.reduce((n,a)=>n+a[i],0)||1)),rec=mat.map((r,i)=>r[i]/(r.reduce((s,a)=>s+a,0)||1));
 return {family:isBase?"Baseline":"V2.2",title,correct:o.correct,n:o.n??o.points,acc:o.accuracy,f1:o.macro_f1,precision:p.reduce((a,b)=>a+b,0)/3,recall:rec.reduce((a,b)=>a+b,0)/3,mat}
 }).filter(Boolean)
}
function benchmarkPage(){
 const j=S.review,s=S.split,active=j?.result?.report||S.h,candidate=j?.action==="retrain",reviews=candidate?[]:(s==="holdout"?S.h.reviews:s==="replay"?S.h.replay_reviews:[]);
 const rows=modelRows(),sel=rows[S.chosenModel]||rows[0],counts=Object.values(active[s].by_class),reviewCount=counts.reduce((a,r)=>a+r.review,0);
 const table=`<div class="tablebox"><table><thead><tr><th>Family</th><th>Model</th><th class="num">Correct</th><th class="num">Accuracy</th><th class="num">Macro F1</th></tr></thead><tbody>${rows.map((r,i)=>`<tr data-act="matrix" data-i="${i}" class="${sel===r?"selected":""}"><td>${badge(r.family,i<3?"blue":"")}</td><td>${btn("matrix",r.title,"","tiny flat",`data-i="${i}"`)}</td><td class="num">${num(r.correct)}</td><td class="num">${pct(r.acc)}</td><td class="num">${fix(r.f1,4)}</td></tr>`).join("")}</tbody></table></div>`;
 const cm=`<div class="between mb"><b>${sel.title}</b>${badge(sel.family,"blue")}</div><div class="matrix"><span></span><span>R6G</span><span>MB</span><span>Water</span>${sel.mat.map((a,i)=>`<span>${["R6G","MB","Water"][i]}</span>${a.map((v,k)=>`<b style="background:${v?(i===k?"#056ea0":"#ffdda2"):"#eef3fa"};color:${v&&i===k?"white":"#243b5a"}">${num(v)}</b>`).join("")}`).join("")}</div><div class="micro mt mb">Rows show true labels. Columns show predictions.</div>${stats([["Macro precision",pct(sel.precision)],["Macro recall",pct(sel.recall)]])}`;
 const checks=`<div class="between">${stats([["Passed",num(sel.n-reviewCount)],["For review",num(reviewCount)],["Review rate",pct(reviewCount/sel.n)]])}<div class="micro">Shared across the three V2.2 classifiers</div></div>`;
 const list=reviews.length?`<div class="tablebox mt"><table><thead><tr><th>Scan</th><th>Point</th><th>Reason</th><th>PCA-SVM</th><th>CNN</th><th>Transformer</th><th></th></tr></thead><tbody>${reviews.map((r,i)=>`<tr data-act="flag" data-i="${i}"><td>${names[r.label]} ${esc(r.session.slice(-2))}</td><td>${r.point}</td><td>${esc(r.screening.replaceAll("_"," "))}</td>${["pca_svm","cnn","transformer"].map(k=>`<td>${names[r[k]]||"—"}</td>`).join("")}<td>${btn("flag","Inspect","","flat tiny",`data-i="${i}"`)}</td></tr>`).join("")}</tbody></table></div>`:"";
 const hint=s==="replay"?"All 6,000 spectra contributed to the final refit. This is an in-sample replay.":s==="validation"?"The validation grids were used to select model settings.":"Retrospective test on three held-out grids, 400 spectra per class. The deployed models were later refitted on all 6,000.";
 const warn=candidate&&j?.request?.settings?.split&&j.request.settings.split!=="original"?"The candidate uses a different grid split. The fixed baselines are not directly comparable.":"";
 main.innerHTML=head("Model benchmark",esc(runName(j))+" · Raw predictions before joint quality checks",btn("export-bench","Export CSV","down"))+
 `<div class="bar">${tabs("split",{holdout:"Holdout · 1,200",validation:"Validation · 1,200",replay:"Replay · 6,000"},s)}${isMatch(j)?badge("Review matches iHub 07","on"):badge("Fixed baselines")}</div>
 <div class="${warn?"warning":"msg"} mb">${warn||hint}</div><div class="grid bench">${panel("Model comparison",badge(num(sel.n)+" spectra"),table,"")}${panel("Confusion matrix","",cm)}</div><div class="mt">${panel("Joint quality review",badge("V2.2","blue"),checks+list)}</div>`;
}
function predictPage(){
 const j=S.prediction,info=j?.result;
 const files=S.sel.map(({session_id,truth},i)=>{
 const r=S.cat.find(s=>s.id===session_id);
 return `<tr><td><b>${esc(fmtName(r)||session_id)}</b><div class="micro name">${esc(session_id)}</div></td><td>${r?.points??"—"}</td><td>${badge(r?.training?"Training replay":"Other scan",r?.training?"":"on")}</td><td><select aria-label="Ground truth ${i+1}" style="min-width:108px" data-truth="${i}">${Object.entries(names).filter(([k])=>!r?.training||k===r.label||k==="Unknown").map(([k,v])=>option(k,v,truth)).join("")}</select></td><td>${btn("remove-scan","","x","flat",`data-i="${i}" aria-label="Remove scan ${i+1}"`)}</td></tr>`}).join("");
 const pick=panel("Selected scans",btn("multi","Browse scans","folder"),`<div class="tablebox"><table><thead><tr><th>Scan folder</th><th>Points</th><th>Source</th><th>Ground truth</th><th></th></tr></thead><tbody>${files}</tbody></table></div><div class="footline between"><span class="small muted">${S.sel.length} of 3 scans · Choose Unknown for unlabeled samples.</span>${btn("submit-predict","Run prediction","play","primary",!files||S.active?"disabled":"")}</div>`,"");
 let output="";
 if(info){
 const group=info.scans[S.sample]||info.scans[0],rows=info.rows.filter(r=>r.session===group.session),n=S.prPoint,pt=rows[n-1]||rows[0];
 const ctrl=tabs("pgroup",Object.fromEntries(info.scans.map((sc,i)=>[i,esc(fmtName(S.cat.find(r=>r.id===sc.session)).slice(0,26)||"Scan "+(i+1))])),S.sample);
 let tally=Object.entries(titles).map(([k,name],i)=>{const v=group.models[k];return `<tr><td>${badge(i<3?"V2.2":"Baseline",i<3?"blue":"")}</td><td>${name}</td>${Object.keys(names).slice(0,3).map(n=>`<td class="num">${num(v.counts[n])}</td>`).join("")}<td class="num">${num(v.invalid)}</td><td class="num">${pct(v.accuracy)}</td></tr>`}).join("");
 output=panel("Prediction results",btn("export-pred","Export predictions","down"),`${ctrl}<div class="between mb mt"><span class="small name">${esc(group.session)}</span>${badge(group.source)}</div>${stats([["Spectra",num(group.total)],["Reference",names[group.truth]??"Unknown"],["Joint review",group.review],["Review rate",pct(group.review/group.total)]])}
 <div class="tablebox mt"><table><thead><tr><th>Family</th><th>Model</th><th class="num">R6G</th><th class="num">MB</th><th class="num">DI water</th><th class="num">Invalid</th><th class="num">Raw accuracy</th></tr></thead><tbody>${tally}</tbody></table></div>
 <div class="between mt"><div class="pager"><label for="prpoint">Point</label><input type="number" id="prpoint" value="${pt.point}" min="1" max="${rows.length}"><span class="micro">/ ${rows.length}</span></div>${badge(pt.screening,pt.screening==="PASS"?"on":"flag")}${btn("inspect-pred","Inspect spectrum","spectrum","tiny")}</div>
 <div class="mt">${stats(Object.keys(titles).slice(0,3).map(k=>[titles[k],names[pt[k]]||"—"]))}</div>`);
 }
 main.innerHTML=head("Sample prediction","Up to three High 300 ms scans · Six models",btn("to-code","Python recipe","code"))+activeBlock()+`<div class="stack">${pick}${output||'<div class="msg">Training-set predictions measure replay performance. For an independent test, choose new scans from Sessions.</div>'}</div>`;
}
function scriptRequest(){
 if(S.code==="predict")return {action:"predict",selections:S.sel};
 if(S.code==="retrain")return {action:"retrain",settings:{...defaults,...S.config}};
 return {action:"review"};
}
function pythonRecipe(){
 const source=JSON.stringify(scriptRequest(),null,4);
 return `"""Raman Intelligence Lab | ${S.code} | Run on the instrument PC."""
import json
import os
import subprocess
from pathlib import Path

root = Path(os.environ.get("RAMAN_ROOT", Path.cwd())).resolve()
if root.name == "Raman_Intelligence_Lab":
    root = root.parent
python = root / "Portable_Raman_Environment" / "Scripts" / "python.exe"
worker = root / "Raman_Intelligence_Lab" / "lab_worker.py"
request = ${source}

def run_analysis(payload):
    command = [str(python), "-I", "-B", "-X", "utf8", str(worker)]
    result = None
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, encoding="utf-8") as process:
        process.stdin.write(json.dumps(payload))
        process.stdin.close()
        for line in process.stdout:
            event = json.loads(line)
            if "error" in event:
                raise RuntimeError(event["error"])
            if "progress" in event:
                print(event["progress"])
            if "result" in event:
                result = event["result"]
    if process.returncode or result is None:
        raise RuntimeError("Raman worker failed")
    return result

${S.code==="retrain"?'if input("Type TRAIN to create a separate candidate: ") != "TRAIN":\n    raise RuntimeError("Canceled")\n':""}result = run_analysis(request)
print(result["analysis_text"])
print(result["baseline_text"])
`;
}
function pythonPage(){
 const payload=scriptRequest();const ready=S.code!=="predict"||payload.selections.length;
 main.innerHTML=head("Python workspace","Export a script or notebook for this computer.",btn("copy-script","Copy","copy","",ready?"":"disabled")+btn("save-script","Python","down","",ready?"":"disabled")+btn("save-notebook","Notebook","down","primary",ready?"":"disabled"))+
 panel("Python recipe",tabs("recipe",{review:"Review",predict:"Predict",retrain:"Retrain"},S.code),
 `<div class="small muted mb">Run locally from the Portable Raman folder or set RAMAN_ROOT first.</div>${S.code==="retrain"?'<div class="warning mb">Uses the settings in Training. Running this recipe asks for confirmation before creating candidate weights.</div>':""}${ready?`<pre class="code">${esc(pythonRecipe())}</pre>`:'<div class="msg">Select scans on the Prediction page first.</div>'}<div class="between mt"><span class="micro">Local worker · No instrument commands</span>${btn("run-recipe","Run this job","play","primary",ready&&!S.active?"":"disabled")}</div>`);
}
function runsPage(){
 if(!S.runDetail && S.review?.action==="review") S.runDetail=S.review;
 const one=S.runDetail;
 const rows=S.runs.map((j,i)=>`<tr data-act="detail" data-i="${i}" class="${j.id===one?.id?"selected":""}"><td>${btn("detail",j.id.slice(0,8),"","tiny flat",`data-i="${i}"`)}</td><td>${dt(j.started)}</td><td>${j.action==="predict"?"Prediction":j.action==="review"?"Review":"Candidate training"}</td><td>${j.action==="predict"?j.request.selections.map(x=>esc(fmtName(S.cat.find(c=>c.id===x.session_id))||x.session_id)).join(", "):"15 grids"}</td><td>${statusBadge(j.status)}</td></tr>`).join("");
 let view="";
 if(one?.result){
 const x=one.result,ref=one.action==="review"&&S.ref,report=x.report;
 let compare="";
 if(ref)compare=`<div class="between mb"><div><h3>iHub 07 comparison</h3><div class="micro name">Reference run ${esc(ref.run_id)}</div></div>${badge(isMatch(one)?"All three outputs match":"Check differences",isMatch(one)?"on":"flag")}</div>`;
 const audit=ref?.audit;
 if(audit && audit.review_id===one.id && audit.ihub_run===ref.run_id && isMatch(one)){
   const mismatches=Object.values(audit.differences).reduce((n,v)=>n+v,0);
   compare+=`<div class="msg mb"><div class="between mb"><b>Point-by-point replay check</b>${btn("save-audit","Export audit","down","tiny")}</div>
   ${stats([["Spectra",num(audit.spectra)],["Predictions",num(audit.classifications)],["Differences",num(mismatches)],["For review",num(audit.flagged)]])}
   <div class="small mt">Five prediction runs checked against the V2.2 and baseline replay files. This verifies reproducibility on the training data.</div>
   <div class="micro mt">${dt(audit.verified_at)} · ${audit.predictions.map(id=>esc(id.slice(0,8))).join(" · ")}</div></div>`;
 }
 const texts=[["Training summary",x.message,ref?.review],["V2.2 output",x.analysis_text,ref?.analysis],["Baseline output",x.baseline_text,ref?.baseline]].filter(v=>v[1]).map(([name,str,target])=>`<details><summary>${name} ${target?badge(str===target?"Exact match":"Different",str===target?"on":"flag"):""}</summary><pre>${esc(str)}</pre>${target&&target!==str?`<pre>${esc(target)}</pre>`:""}</details>`).join("");
 view=panel("Run "+one.id.slice(0,8),`<div class="actions">${btn("json-job","JSON","down")}${btn("restore",report?"View training":"View prediction","","primary")}</div>`,compare+texts+`<details><summary>Settings and progress</summary><pre>${esc(JSON.stringify(one.request,null,2))}\n\n${esc(one.progress.join("\n\n"))}</pre></details>`);
 }else if(one?.error)view=`<div class="warning">${esc(one.error)}</div>`;
 main.innerHTML=head("Run history","Saved results and settings",btn("reload-runs","Refresh","refresh"))+activeBlock()+`<div class="stack">${view}${panel("Recent jobs",badge(S.runs.length+" jobs"),rows?`<div class="tablebox"><table><thead><tr><th>Run ID</th><th>Started</th><th>Job</th><th>Input</th><th>Status</th></tr></thead><tbody>${rows}</tbody></table></div>`:'<div class="body muted">No local jobs yet.</div>',"")}</div>`;
}
function requestFit(){
 const summary=Object.entries(S.config).filter(([k,v])=>String(v)!==String(defaults[k])).map(([k,v])=>`${esc(k)} = ${esc(v)}`).join(", ");
 dialog("Train a new candidate?",`<div class="gap"><p>Use all 15 frozen grids for V2.2 model selection, evaluation and refitting. The current weights and baselines stay unchanged.</p><div class="msg">${summary||"Default settings"}</div><p class="small muted">A new candidate folder will be saved under Machine_Learning / experiments. Training uses local CPU time.</p></div>`,btn("close","Cancel")+btn("confirm-train","Train candidate","play","primary"),true);
}
function pageChange(t){
 if(t.dataset.truth!==undefined){S.sel[+t.dataset.truth].truth=t.value;S.prediction=null;render()}
 if(t.id==="prpoint"){S.prPoint=Math.max(1,Math.min(+t.max,Math.round(+t.value||1)));render()}
}
async function pageAction(a,k,i,b){
 switch(a){
 case "mode":S.mode=k;break;
 case "reset-params":S.config={};break;
 case "model":S.model=k;break;
 case "epoch-view":S.epochView=k;break;
 case "bench-link":return go("bench");
 case "to-code":S.code=S.page==="predict"?"predict":S.mode;return go("code");
 case "start-train":
  if(S.mode==="review")return await submit({action:"review"});
  for(const t of $$("input[data-cfg]")){if(!t.checkValidity()){t.closest("details").open=true;t.reportValidity();return}}
  return requestFit();
 case "confirm-train":modal.close();S.mode="retrain";if(S.page!=="train")go("train");return await submit({action:"retrain",settings:{...S.config}});
 case "split":S.split=k;S.chosenModel=0;break;
 case "matrix":S.chosenModel=i;break;
 case "export-bench":return csv(`raman_${S.split}.csv`,modelRows().map(r=>({evaluation:S.split,run:S.review?.id||"run_01",family:r.family,model:r.title,n:r.n,correct:r.correct,raw_accuracy:r.acc,macro_precision:r.precision,macro_recall:r.recall,macro_f1:r.f1,confusion_R6G_MB_Water:JSON.stringify(r.mat)})));
 case "flag":{const p=(S.split==="holdout"?S.h.reviews:S.h.replay_reviews)[i];return inspect(p.session,p.point)}
 case "remove-scan":S.sel.splice(i,1);S.prediction=null;S.sample=0;break;
 case "submit-predict":return await submit({action:"predict",selections:S.sel});
 case "pgroup":S.sample=+k;S.prPoint=1;break;
 case "inspect-pred":return inspect(S.prediction.result.scans[S.sample].session,S.prPoint);
 case "export-pred":return csv(`predictions_${S.prediction.id.slice(0,8)}.csv`,S.prediction.result.rows);
 case "recipe":S.code=k;break;
 case "save-script":return download(`raman_${S.code}.py`,pythonRecipe(),"text/plain");
 case "save-notebook":{
 const book={nbformat:4,nbformat_minor:5,metadata:{kernelspec:{display_name:"Python 3",language:"python",name:"python3"}},cells:[{id:"lab-run",cell_type:"code",metadata:{},execution_count:null,outputs:[],source:pythonRecipe().split(/(?<=\n)/)}]};
 return download(`raman_${S.code}.ipynb`,JSON.stringify(book,null,2),"application/x-ipynb+json")}
 case "copy-script":await navigator.clipboard.writeText(pythonRecipe());return notify("Python recipe copied.");
 case "run-recipe":if(S.code==="retrain")return requestFit();S.mode="review";go(S.code==="predict"?"predict":"train");return await submit(scriptRequest());
 case "reload-runs":await refreshJobs();S.runDetail=null;break;
 case "detail":S.runDetail=await api("runs/"+S.runs[i].id);window.scrollTo(0,0);break;
 case "save-audit":return download("raman_replay_audit.json",JSON.stringify(S.ref,null,2),"application/json");
 case "json-job":return download(`raman_${S.runDetail.id.slice(0,8)}.json`,JSON.stringify(S.runDetail,null,2),"application/json");
 case "restore":{
 let j=S.runDetail;if(j.action==="predict"){S.prediction=j;S.sel=j.request.selections.map(p=>({...p}));S.sample=0;S.prPoint=1;return go("predict")}
 S.review=j;S.mode=j.action;S.config={...j.request.settings};S.split="holdout";S.chosenModel=0;return go("train")}
 default:return;
 }
 await render();
}
