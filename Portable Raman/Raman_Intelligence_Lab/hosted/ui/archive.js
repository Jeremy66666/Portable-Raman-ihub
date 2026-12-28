"use strict";

// Only the fifteen published grids and the recorded V2.2 jobs are available here.
// No request is ever sent to a workstation, instrument, or training service.
window.resultsArchive = (() => {
 const cache = new Map();
 const labels = ["R6G","Methylene_Blue","DI_Water"];
 const keys = ["pca_svm","cnn","transformer","baseline_svm","baseline_deepcnn","baseline_transformer"];

 function record(id) {
  if (!/^(history|reference|runs|[a-f0-9]{32})$/.test(id)) throw Error("Unknown record.");
  if (!cache.has(id)) cache.set(id, (async()=>{
   const reply=await fetch("/records/"+id+".json");
   if(reply.status===401){location.replace("/login");throw Error("Session expired.")}
   if (!reply.ok) throw Error("Could not open this saved analysis.");
   const data=await reply.json();
   if (id.length===32 && (data.id!==id || data.status!=="completed")) throw Error("Invalid run record.");
   return data;
  })().catch(e=>{cache.delete(id);throw e}));
  return cache.get(id);
 }

 async function replay(selections) {
  if (!selections.length || selections.length>3) throw Error("Select one to three scans.");
  const runs=await record("runs");
  const parts=await Promise.all(selections.map(async ({session_id,truth})=>{
   const lookup=runs.filter(j=>j.action==="predict"&&j.request.selections.some(x=>x.session_id===session_id));
   if (lookup.length!==1) throw Error("Could not identify a unique replay for the selected scan.");
   const job=await record(lookup[0].id);
   const scan=job.result.scans.find(g=>g.session===session_id);
   const rows=job.result.rows.filter(row=>row.session===session_id);
   if (!scan||rows.length!==scan.total||rows.some((row,i)=>row.point!==i+1)) throw Error("Incomplete saved predictions.");
   if (truth===scan.truth) return {scan,rows};
   if (truth!=="Unknown") throw Error("This label does not match the training set.");
   const copy=structuredClone(scan);
   copy.truth=truth;
   for (const v of Object.values(copy.models)) Object.assign(v,{accuracy:null,scored:0,correct:0});
   return {scan:copy,rows:rows.map(row=>{
    const out={...row,ground_truth:""};
    for(const k of keys) if(k+"_correct" in out) out[k+"_correct"]="";
    return out;
   })};
  }));
  return {id:"replay",result:{scans:parts.map(p=>p.scan),rows:parts.flatMap(p=>p.rows)}};
 }

 // Recompute confusion matrices and QC counts from all recorded point-level votes.
 async function checkReplay(catalog){
  const [ref,h]=await Promise.all([record("reference"),record("history")]);
  const audit=ref.audit,review=await record(audit.review_id);
  const jobs=await Promise.all(audit.predictions.map(record));
  const sessionLabels=new Map(catalog.map(r=>[r.id,r.label]));
  const unique=new Set(), matrices=keys.map(()=>labels.map(()=>[0,0,0]));
  const flags=new Map(h.replay_reviews.map(r=>[r.session+"/"+r.point,r.screening]));
  let reviewed=0;
  if(review.result.message!==ref.review||review.result.analysis_text!==ref.analysis||
     review.result.baseline_text!==ref.baseline||ref.run_id!==audit.ihub_run)
   throw Error("The saved review differs from iHub 07.");
  for (const j of jobs) for(const row of j.result.rows){
   const id=row.session+"/"+row.point, label=sessionLabels.get(row.session), i=labels.indexOf(label);
   if(i<0||row.ground_truth!==label||unique.has(id)||!Number.isInteger(row.point)||row.point<1||row.point>400)
    throw Error("Missing, duplicate or mislabeled replay point.");
   unique.add(id);
   if(row.screening!==(flags.get(id)??"PASS"))throw Error("A recorded quality decision differs.");
   if(row.screening!=="PASS")reviewed++;
   keys.forEach((key,k)=>{
    const v=labels.indexOf(row[key]);
    if(v<0)throw Error("Incomplete model vote.");
    matrices[k][i][v]++;
   });
  }
  const expected=[...keys.slice(0,3).map(k=>h.replay.classifiers[k]),...["pca_svm","deepcnn","ramanformer"].map(k=>h.baseline.replay[k])];
  if (catalog.length!==15||unique.size!==6000||unique.size!==audit.spectra||reviewed!==audit.flagged||
      matrices.some((m,i)=>JSON.stringify(m)!==JSON.stringify(expected[i].confusion)))
   throw Error("Check the saved matrices and quality decisions.");
  return {spectra:unique.size,votes:unique.size*keys.length,reviewed};
 }
 return {record,replay,checkReplay};
})();
