'use strict';

// Build-time overlay for the PCL image only. Never run against a live server.
const fs = require('node:fs');
const path = require('node:path');
const { createHash } = require('node:crypto');
const { Script } = require('node:vm');
const assert = require('node:assert/strict');

const PROJECT = '00000000-0000-4000-8000-000000000001';
const PCL = '00000000-0000-4000-8000-000000000002';
const LAUNCHER = '12.3ppx~ijh5~.js';
const ASSETS = {
  [LAUNCHER]: '5583b673bde9a5a4b5265644c5abb36ed42c1655942bb594b0b9af7b8042697e',
  '01i_mm9fapao0.js': 'cb9132a68b71b8acd8a9d5b3d8f20f0ea1f784569f0ab4a83a5d2a2a5051dbd7',
  '0av-kp-lryb.-.js': 'ba108f92d765a5c8205c3c0a9599e0d73f1fcbc951b83ad965cd2949ae0e2502'
};
const REFERENCES = {
  'project.html': '6d7e7ab9f433ae34af705d9929dd3087e1ca377e080551ae68a575d4b53c4817',
  'project.rsc': '41e40a90af1d2f5d52d4af74029abe25b519b53f12d8ac90feed12e70fbf815f',
  'project/page_client-reference-manifest.js': '02d1af92e6d96eaed4dcece0146d88e92e6dda8d7da912b61b61a671941c0117',
  'project.segments/_full.segment.rsc': '41e40a90af1d2f5d52d4af74029abe25b519b53f12d8ac90feed12e70fbf815f',
  'project.segments/project/__PAGE__.segment.rsc': '5ded13c228dea4656d27c210cd2ccd59509deb0b9570ee41c9759fa2347e4bc1',
  'project/[project_id]/page_client-reference-manifest.js': '87a94086d23f74c2228f3faee4ecad11f3ba65682ac510a73ade79cd10d7d5a6',
  'project/[project_id]/[...file_path]/page_client-reference-manifest.js': '317b0b72ed40cf92df266d2f92c752fccfb29635e10262b6c1e85878434c7b39',
  'project/[project_id]/capability/[service_id]/[capability_id]/page_client-reference-manifest.js':
    '9c21df55494a5a377fa45895c5d3cffdcd39423d01800e3845151138c96b0281'
};

// Only the following pure functions are embedded in the three browser bundles.
// Use the active route's project ID. Never mutate shared SWR results or local storage.
function launcherRows(portable, broker, rows) {
  return rows.filter(row => portable
    ? String(row.brokerId) === broker && ['Portable_Raman', 'Globus_Transfer', 'Machine_Learning'].includes(row.capabilityName)
    : String(row.brokerId) !== broker);
}

function brokerOptions(portable, broker, rows) {
  return rows?.filter(row => (String(row.id) === broker) === portable);
}

function selectedBroker(portable, broker, model) {
  if (portable && (model.task_groups ?? []).every(group => !group.tasks?.length)) {
    return broker;
  }
  return model.selected_broker_id == null ? null : String(model.selected_broker_id);
}

function services(portable, broker, id, rows) {
  if (!portable) return String(id) === broker ? [] : rows;
  if (String(id) !== broker) return [];
  return rows.filter(row => String(row.broker_id) === broker &&
    ['portable-raman', 'raman-globus-transfer', 'raman-machine-learning'].includes(row.name));
}

// Only the menu label drops the project prefix. Keep the registry name for routing.
function serviceLabel(portable, broker, row) {
  const name = portable && String(row.broker_id) === broker ? row.name.replace(/^raman-/, '') : row.name;
  return name.replaceAll('-', ' ').toUpperCase();
}

function capabilities(portable, broker, rows) {
  if (!portable) return rows;
  return rows.filter(row => ['Portable_Raman', 'Globus_Transfer', 'Machine_Learning'].includes(row.name) &&
    (row.broker_id == null || String(row.broker_id) === broker));
}

// Change only the add-node menu. Existing campaigns still resolve their full
// metadata. Keep the original list while the previous service is registered.
function menuEndpoints(portable, broker, row) {
  const names = Object.keys(row.endpoints_schema.endpoints);
  if (portable && String(row.broker_id) === broker && row.name === 'Machine_Learning') {
    const visible = ['input_data', 'train_models', 'analysis_pca_svm', 'analysis_cnn', 'analysis_transformer',
      'baseline_svm', 'baseline_deepcnn', 'baseline_transformer'].filter(name => names.includes(name));
    if (visible.length) return visible;
  }
  return names.sort((a,b) => a.localeCompare(b));
}

// iHub sends an empty data_mapping for a newly drawn wire. Pair the two
// requests at execution time so independent Campaigns cannot share an upload.
function bindFocusTransfer(portable, broker, selected, campaign, newId) {
  if (!portable || String(selected) !== broker) return campaign;
  const run = structuredClone(campaign);
  const endpoint = (task, name, op) => task?.hierarchy === 'capability' &&
    task.capability === name && task.operation_id === op &&
    task.capability_metadata?.name === name && String(task.capability_metadata.broker_id) === broker;
  const focus = task => endpoint(task, 'Portable_Raman', 'auto_focus');
  const transfer = task => endpoint(task, 'Globus_Transfer', 'globus_transfer');
  for (const group of run.task_groups) {
    const tasks = new Map(group.tasks.map(task => [task.id, task]));
    for (const task of tasks.values()) {
      if ((focus(task) || transfer(task)) && task.manual_input_values?.focus_id)
        throw Error('Leave focus_id blank. Link Auto Focus directly to Globus Transfer.');
    }
    // Match the editor's logical endpoints even when the wire is drawn backwards.
    const wires = [];
    for (const {source, target, sourceHandle, targetHandle, data} of group.ui_edges ?? []) {
      const reverse = sourceHandle === 'input-left' && targetHandle === 'output-right';
      if (!reverse && !(sourceHandle === 'output-right' && targetHandle === 'input-left') &&
          !(sourceHandle == null && targetHandle == null)) continue;
      const from = tasks.get(reverse ? target : source);
      const to = tasks.get(reverse ? source : target);
      const inputs = (data?.data_mapping ?? []).map(m => m.target_parameter);
      if ((focus(to) || transfer(to)) && inputs.includes('focus_id'))
        throw Error('Remove the focus_id mapping. The wire supplies it automatically.');
      if (from && to) wires.push({from, to, inputs, dependency:data?.isDependencyEdge !== false});
    }
    for (const {from, to, dependency} of wires) {
      if (!dependency || !focus(from) || !transfer(to) || !to.task_dependencies?.includes(from.id)) continue;
      if (from.manual_input_values?.focus_id || to.manual_input_values?.focus_id)
        throw Error('Connect one Auto Focus to one Globus Transfer per measurement.');
      if (to.manual_input_values?.session_id || wires.some(w => w.to === to && w.inputs.includes('session_id')))
        throw Error('Clear session_id to upload this Auto Focus run, or disconnect the wire to transfer an existing session.');
      const focus_id = newId();
      from.manual_input_values = {...from.manual_input_values, focus_id};
      to.manual_input_values = {...to.manual_input_values, focus_id};
    }
  }
  return run;
}

// Inject into the Raman project editor bundle. Reuse iHub's draft handling and
// upstream mapping. Browse matches one local completion record, never uploads files.
function ramanInputs(React, project, broker) {
  const h = React.createElement;
  const Catalog = React.createContext(null);
  const paths = ['session_id', 'truth', 'session_id_2', 'truth_2', 'session_id_3', 'truth_3'];
  const scope = (id, node, fields) => {
    const cap = node.capability;
    if ((id || globalThis.location?.pathname?.split('/')[3]) !== project ||
        cap?.name !== 'Machine_Learning' || String(cap.broker_id) !== broker ||
        !Number.isSafeInteger(cap.service_id)) return fields;
    // Leave data_id and its upstream wire in the standard editor.
    if (node.endpoint === 'train_models') {
      return fields.map(f => f.path === 'mode' ? {...f,ramanChoices:['Review','Retrain']} :
        f.path === 'advanced' ? {...f,ramanAdvanced:true} : f);
    }
    if (!['pure_compare','input_data'].includes(node.endpoint) ||
        fields.length !== 6 || paths.some(path => !fields.some(f => f.path === path))) return fields;
    return paths.map(path => ({...fields.find(f => f.path === path), ramanService:cap.service_id,
      ramanInputData:node.endpoint === 'input_data'}));
  };
  const button = {cursor:'pointer', font:'inherit', fontSize:12, color:'var(--mantine-color-blue-7)',
    background:'transparent', border:0, padding:'2px 3px'};
  const control = {background:'var(--mantine-color-body)', color:'var(--mantine-color-text)',
    border:'1px solid var(--mantine-color-default-border, #ced4da)', borderRadius:6,
    height:31, width:'100%', minWidth:0, font:'inherit', fontSize:12, padding:'2px 5px'};
  function Choice({choices,value,onChange,onCommit,disabled,label}) {
    const selected = value || choices[0];
    return h('label',{className:'nodrag nowheel nopan', style:{display:'grid',
      gridTemplateColumns:'40% minmax(0,1fr)',alignItems:'center',gap:8,fontSize:13,fontWeight:600}},
      'Mode', h('select',{style:control,'aria-label':label,
      disabled,value:selected,onChange:e=>{onChange(e.currentTarget.value);onCommit();}},
      !choices.includes(selected) ? h('option',{value:selected,disabled:true},selected) : null,
      ...choices.map(name=>h('option',{key:name,value:name},name))));
  }
  // Keep one ordinary iHub string draft. A blank draft uses the original
  // protocol. Each override is data only and the station validates it again.
  const defaults = {normalization:'minmax',split:'original',seed:42,pca_components:20,
    kernel:'rbf',svm_c:'auto',gamma:'auto',cnn_epochs:30,cnn_lr:0.0007,cnn_batch:64,
    transformer_epochs:30,transformer_lr:0.0007,transformer_batch:64,
    water_quantile:0.99,dye_similarity:'auto'};
  function optionsFrom(raw) {
    if (!raw) return {};
    try {
      const data = JSON.parse(raw);
      if (data && typeof data==='object' && !Array.isArray(data) &&
          Object.keys(data).every(k=>Object.hasOwn(defaults,k) &&
          ['string','number'].includes(typeof data[k]))) return data;
    } catch {}
    return null;
  }
  function editOptions(previous,key,next) {
    const data = {...previous,[key]:next};
    if (key==='kernel' && next==='linear') delete data.gamma;
    if (next===defaults[key]) delete data[key];
    return Object.keys(data).length ? JSON.stringify(data) : '';
  }
  function TrainingPanel({children}) {
    return h('div',{className:'nodrag nowheel nopan','data-training-panel':'',
      style:{display:'flex',flexDirection:'column',gap:7,overflowY:'auto',maxHeight:'100%',
        padding:'6px 10px 6px 0',overscrollBehavior:'contain'}},children);
  }
  function Advanced({value,onChange,onCommit,disabled}) {
    const [tab,switchTab] = React.useState('Data');
    const edits = optionsFrom(value);
    const cfg = {...defaults,...edits};
    const count = edits && Object.keys(edits).length;
    const save = (key,next,commit=true)=>{
      onChange(editOptions(edits,key,next));
      if(commit) onCommit();
    };
    const input = {...control,boxSizing:'border-box',height:28};
    const line = {display:'grid',gridTemplateColumns:'40% minmax(0,1fr)',gap:8,alignItems:'center'};
    const hint = {color:'var(--mantine-color-dimmed)',lineHeight:1.35};
    const select = (key,label,options,current=cfg[key],choose=v=>save(key,v))=>
      h('label',{key,style:line},label,h('select',{disabled,style:input,'aria-label':label,
        value:current,onChange:e=>choose(e.currentTarget.value)},
        ...Object.entries(options).map(([v,title])=>h('option',{value:v,key:v},title))));
    const number = (key,label,min,max,step='any')=>{
      const auto = defaults[key]==='auto';
      const val = cfg[key]==='auto' ? '' : cfg[key];
      return h('label',{key,style:line},label,h('input',{type:'number',step,min,max,
        value:val,placeholder:auto?'Auto':String(defaults[key]),'aria-label':label,
        title:(auto?'Blank for Auto · ':'')+min+' to '+max,style:input,disabled,
        onChange:e=>save(key,e.currentTarget.value,false),
        onKeyDown:e=>{if(e.key==='Enter'){e.preventDefault();e.currentTarget.blur();}},
        onBlur:e=>{
          const field = e.currentTarget;
          if (field.validity.badInput || !field.checkValidity()) {
            field.reportValidity();
            return;
          }
          save(key,field.value==='' ? defaults[key] : Number(field.value));
        }}));
    };
    function fields() {
      if (tab==='Data') return [
        select('normalization','Normalization',{minmax:'Min-Max',l2:'Min-Max + L2'}),
        select('split','Grid split',{original:'Original',swap:'Swap validation / test',seeded:'Shuffle by seed'}),
        number('seed','Random seed',0,2147483647,1),
        h('div',{key:'note',style:hint},'Whole grids · 60% training, 20% validation, 20% test.')];
      if (tab==='PCA-SVM') return [
        number('pca_components','PCA components',2,128,1),
        select('kernel','Kernel',{rbf:'RBF',linear:'Linear'}),
        number('svm_c','SVM C',0.0001,1000),
        ...(cfg.kernel==='linear' ? [] : [
          select('gammaMode','Gamma',{auto:'Auto',scale:'Scale',custom:'Custom'},
            ['auto','scale'].includes(cfg.gamma)?cfg.gamma:'custom',
            v=>save('gamma',v==='custom'?0.01:v)),
          ...(['auto','scale'].includes(cfg.gamma)?[]:[number('gamma','Gamma value',0.000001,10)])])];
      if (tab==='Rejection') return [
        number('water_quantile','Water quantile',0.90,1),
        number('dye_similarity','Dye similarity',0,1),
        h('div',{key:'note',style:hint},'Water quantile ranges from 0.90 to 1. Leave dye similarity blank for Auto.')];
      const prefix = tab.toLowerCase();
      return [number(prefix+'_epochs','Max epochs',1,100,1),
        number(prefix+'_lr','Learning rate',0.000001,0.01),
        select(prefix+'_batch','Batch size',{16:16,32:32,64:64,128:128},
          cfg[prefix+'_batch'],v=>save(prefix+'_batch',Number(v)))];
    }
    return h('details',{className:'nodrag nowheel nopan',style:{fontSize:12},
      onToggle:e=>{
        const panel = e.currentTarget.closest('[data-training-panel]');
        if (panel) panel.scrollTop=e.currentTarget.open ? panel.scrollHeight : 0;
      }},
      h('summary',{style:{...button,fontWeight:600,background:'var(--mantine-color-blue-light)',
        borderRadius:6,padding:'7px 9px'}},'Advanced settings · ',
        edits ? (count?count+' changed':'Defaults') : 'Check settings'),
      h('div',{style:{display:'grid',gap:6,padding:'7px 0 3px'}},
        h('div',{style:{display:'flex',gap:6,alignItems:'center'}},
          h('select',{value:tab,style:input,'aria-label':'Settings group',
            onChange:e=>switchTab(e.currentTarget.value)},
            ...['Data','PCA-SVM','CNN','Transformer','Rejection'].map(t=>h('option',{key:t,value:t},t))),
          h('button',{type:'button',style:{...button,whiteSpace:'nowrap'},disabled:disabled||!value,
            onClick:()=>{onChange('');onCommit();}},'Reset all')),
        ...(edits?fields():[h('div',{key:'error',role:'alert'},'Invalid settings. Reset all to restore defaults.')]),
        h('div',{style:hint},'V2.2 only · Review previews · Retrain saves a copy')));
  }
  async function getCatalog(service, signal) {
    const response = await fetch('/api/v1/capabilities/' + service, {
      credentials:'same-origin', cache:'no-store', signal
    });
    if (!response.ok) throw Error('Unavailable');
    const data = await response.json();
    const row = (Array.isArray(data) ? data : [data]).find(x =>
      x.name === 'Machine_Learning' && x.service_id === service && String(x.broker_id) === broker);
    const items = row?.endpoints_schema?.['x-raman-folders'];
    if (!items || !['sessions','database'].every(key=>Array.isArray(items[key]) &&
        items[key].every(name=>typeof name === 'string' && name.length <= 64))) throw Error('No catalog');
    return items;
  }
  async function matchDirectory(dir, items) {
    // Browser handles do not reveal absolute paths. Match the selected scan
    // against the station copy without sending the handle, bytes or digest.
    const name = dir.name;
    const matches = [...items.sessions,...items.database].filter(v=>v===name);
    if (matches.length !== 1)
      return {error:'Select a completed High 300 ms scan in sessions or Data_Base. For new scans, refresh in a minute.'};
    const expected = items.completion_sha256?.[name];
    if (typeof expected !== 'string' || !/^[a-f0-9]{64}$/.test(expected))
      return {error:'Station record unavailable. Refresh and try again.'};
    const record = await (await dir.getFileHandle('completion.json')).getFile();
    if (!record.size || record.size > 4*1024*1024)
      return {error:'Invalid scan completion record.'};
    const digest = await globalThis.crypto.subtle.digest('SHA-256',await record.arrayBuffer());
    const actual = Array.from(new Uint8Array(digest),b=>b.toString(16).padStart(2,'0')).join('');
    if (actual !== expected) return {error:'Another scan has this name. Select the matching station folder.'};
    return {name};
  }
  function Panel({service, inputData, children}) {
    const [list, set] = React.useState(null);
    const [notice, show] = React.useState('');
    const [error, fail] = React.useState(false);
    const [tick, refresh] = React.useReducer(v=>v+1, 0);
    React.useEffect(() => {
      const controller = new AbortController();
      async function load() {
        try {
          const items = await getCatalog(service, controller.signal);
          if (!controller.signal.aborted) { set(items); fail(false); }
        } catch {
          if (!controller.signal.aborted) fail(true);
        }
      }
      load();
      const timer = setInterval(()=>{if(!document.hidden) load();}, 12000);
      return ()=>{clearInterval(timer); controller.abort();};
    }, [service,tick]);
    const status = error ? 'List unavailable. Use Type or refresh.' :
      !list ? 'Loading folders…' : list.sessions.length + ' in sessions · ' + list.database.length + ' in database';
    return h(Catalog.Provider,{value:{list,service,show}},
      h('div',{className:'nodrag nowheel nopan',style:{padding:'10px 9px 6px 0',fontSize:12}},
        h('div',{style:{display:'flex',alignItems:'center',justifyContent:'space-between',gap:6}},
          h('span',{role:'status',style:{color:error?'#b54708':'var(--mantine-color-dimmed)'}},status),
          h('button',{type:'button',style:button,onClick:()=>{show('');refresh();}},'Refresh')),
        h('div',{style:{display:'grid',gridTemplateColumns:'minmax(0, 1fr) 100px',
            gap:'7px 8px',alignItems:'center',marginTop:8}},
          h('strong',null,'Scan folder'),h('strong',null,'Ground truth'),children),
        h('div',{role:'status',style:{marginTop:8,color:notice?'#b54708':'var(--mantine-color-dimmed)',lineHeight:1.35}},
          notice || (inputData
            ? 'Leave all three rows blank for the 15 training grids. Choose 1–3 folders for analysis only.'
            : 'Choose 1–3 scans from sessions or Data_Base. Unknown skips accuracy.'))));
  }
  function Field({path,value,onChange,onCommit,disabled}) {
    const {list,service,show} = React.useContext(Catalog);
    const [typing, toggle] = React.useState(false);
    const [busy, setBusy] = React.useState(false);
    const pending = React.useRef(null);
    React.useEffect(()=>{
      setBusy(false);
      return ()=>{pending.current?.abort(); pending.current=null;};
    },[service,disabled,path,value]);
    const edit = React.useRef(null);
    const index = path.split('_').at(-1);
    const num = ['2','3'].includes(index) ? index : '1';
    const option = (v,label=v)=>h('option',{key:v,value:v,title:v},label);
    const select = e=>{show('');onChange(e.currentTarget.value); onCommit();};
    const common = {disabled:disabled||busy,style:control,value:value ?? '',onChange:select};
    if (path.startsWith('truth')) {
      return h('select',{...common,'aria-label':'Ground truth '+num},
        ...['Unknown','R6G','MB','DI Water'].map(v=>option(v)));
    }
    const label = 'Scan folder '+num;
    async function browse() {
      if (disabled || pending.current) return;
      if (typeof globalThis.showDirectoryPicker !== 'function' || !globalThis.crypto?.subtle) {
        show('Open iHub in Edge or Chrome on localhost, or use the list or Type.');
        return;
      }
      const controller = new AbortController();
      pending.current = controller;
      const {signal} = controller;
      const warn = text=>show('Folder '+num+' unchanged. '+text);
      try {
        // Invoke from the button gesture, before any network or file I/O.
        const chosen = globalThis.showDirectoryPicker({id:'raman-scans',mode:'read'});
        setBusy(true);
        show('');
        const dir = await chosen;
        if (signal.aborted) return;
        const items = await getCatalog(service,signal);
        if (signal.aborted) return;
        const result = await matchDirectory(dir,items);
        if (signal.aborted) return;
        if (result.error) return warn(result.error);
        onChange(result.name);
        onCommit();
        toggle(false);
      } catch (err) {
        if (signal.aborted || err.name==='AbortError') return;
        warn(err.name==='NotFoundError' ? 'Select the folder containing completion.json.' :
          'Could not check this folder. Try again or use the list.');
      } finally {
        if (pending.current===controller) {pending.current=null;setBusy(false);}
      }
    }
    const groups = [['sessions','New scans · sessions'],['database','Data_Base']];
    const reference = num==='1' && value==='@reference';
    const extra = value && !reference && !groups.some(([key])=>list?.[key]?.includes(value));
    const field = typing ?
      h('input',{...common,ref:edit,'aria-label':label,placeholder:'Type folder name',type:'text',
        onChange:e=>{show('');onChange(e.currentTarget.value);},onBlur:onCommit,onKeyDown:e=>{if(e.key==='Enter')onCommit();}}) :
      h('select',{...common,'aria-label':label,title:value||label},
        option('',num==='1'?'Select folder…':'Optional folder '+num),
        extra ? option(value) : null,
        ...groups.filter(([key])=>list?.[key]?.length).map(([key,title])=>
          h('optgroup',{key,label:title},...list[key].map(v=>option(v)))),
        num==='1'?option('@reference','Replay all three 01 scans'):null);
    return h('div',{style:{display:'flex',minWidth:0,alignItems:'center',gap:3}},
      h('span',{style:{color:'var(--mantine-color-dimmed)'}},num),
      h('button',{type:'button',disabled:disabled||busy,'aria-label':'Browse folder '+num,
        title:'Choose a scan folder on this computer',onClick:browse,
        style:{...button,background:'var(--mantine-color-blue-light)',borderRadius:5,padding:'6px 5px'}},
        busy?'…':'Browse'),field,
      h('button',{type:'button',style:button,disabled:disabled||busy,'aria-label':(typing?'List':'Type')+' folder '+num,
        onClick:()=>{toggle(!typing); if(!typing)requestAnimationFrame(()=>edit.current?.select());}},
        typing?'List':'Type'));
  }
  return {scope,Panel,Field,Choice,TrainingPanel,Advanced,matchDirectory,optionsFrom,editOptions};
}

function sha(content) {
  return createHash('sha256').update(content).digest('hex');
}

function replaceOne(text, marker, replacement) {
  const i = text.indexOf(marker);
  assert(i >= 0 && i === text.lastIndexOf(marker), 'Unexpected UI version at ' + marker);
  return text.slice(0, i) + replacement + text.slice(i + marker.length);
}

function transform(name, source, broker) {
  const inline = (fn, id, args) => '(' + fn.toString() + ')(' + id + '===' +
    JSON.stringify(PROJECT) + ',' + JSON.stringify(broker) + ',' + args + ')';
  if (name === LAUNCHER) {
    // The stock 15-character label would trim the final letter of Machine_Learning.
    source = replaceOne(source, 'children:r.label.substring(0,15)',
      'children:r.capabilityName==="Machine_Learning"&&String(r.brokerId)===' +
      JSON.stringify(broker) + '?"Machine Learning":r.label.substring(0,15)');
    // Apply before search and counts. The Create a document section is unchanged.
    return replaceOne(source,
      'l.map(e=>{let a="Browse capabilities"===e.groupName,r=a?',
      'l.map(e=>{let a="Browse capabilities"===e.groupName;if(a)e={...e,capabilities:' +
        inline(launcherRows, 'h', 'e.capabilities') + '};let r=a?');
  }

  let out = source;
  const change = (marker, replacement) => { out = replaceOne(out, marker, replacement); };

  // The editor has already resolved file/code inputs and removed selected_broker_id.
  // The second argument is the actual broker selected for this POST.
  const start = 'async function oi(e,t){return console.log("Running campaign..."),fetch(';
  change(start, 'async function oi(e,t){e=' + inline(bindFocusTransfer,
    'globalThis.location.pathname.split("/")[3]', 't,e,()=>globalThis.crypto.randomUUID().replaceAll("-","")') +
    ';return console.log("Running campaign..."),fetch(');

  // Limit only this campaign's broker options. Recovery of a nonempty document
  // must never silently redirect an existing run to a different instrument.
  change('{data:eW}=(0,a.default)("/api/v1/brokers",nm),',
         '{data:stationBrokers}=(0,a.default)("/api/v1/brokers",nm),eW=(0,c.useMemo)(()=>' +
          inline(brokerOptions, 'x', 'stationBrokers') + ',[x,stationBrokers]),');
  change('useCampaignModelPersistence)({campaignData:e,historicalCampaignModel:es',
         'useCampaignModelPersistence)({stationProject:x,campaignData:e,historicalCampaignModel:es');
  change('"useCampaignModelPersistence",0,function({campaignData:e,',
         '"useCampaignModelPersistence",0,function({stationProject,campaignData:e,');
  const select = inline(selectedBroker, 'stationProject', 'e');
  change('[c,s]=(0,b.useState)(null!=e.selected_broker_id?String(e.selected_broker_id):null)',
         '[c,s]=(0,b.useState)(' + select + ')');
  change('()=>{a(e),s(Q(e))},[e]', '()=>{a(e),s(' + select + ')},[e,stationProject]');

  // Preserve PCL's existing EBL/ALD optimizer pairing and the general renderers.
  change('I=T??[],M=function(e){let t=new Map,n=e.filter',
         'I=' + inline(services, 'r', 'e,T??[]') + ',M=function(e){let t=new Map,n=e.filter');
  change('(R,{service:e,optimizerServiceId:M.get(e.id),',
         '(R,{stationProject:r,service:e,optimizerServiceId:M.get(e.id),');
  const menuArgs = 'service:e,optimizerServiceId:n,portalTarget:i,onSelectEndpoint:a,onSelectEvent:c}){';
  change('function R({' + menuArgs,
         'function R({stationProject,' + menuArgs + 'const stationEndpoints=n=>' +
         inline(menuEndpoints, 'stationProject', 'n') + ';');
  change('Object.keys(n.endpoints_schema.endpoints).length+Object.keys(n.endpoints_schema.events??{}).length',
         'stationEndpoints(n).length+Object.keys(n.endpoints_schema.events??{}).length');
  change('Object.keys(n.endpoints_schema.endpoints).sort((e,t)=>e.localeCompare(t)).map(e=>',
         'stationEndpoints(n).map(e=>');
  change('e.name.replaceAll("-"," ").toUpperCase()', inline(serviceLabel, 'stationProject', 'e'));
  change('m=[...g??[],...w??[]].sort((e,t)=>e.name.localeCompare(t.name))',
         'm=' + inline(capabilities, 'stationProject', '[...g??[],...w??[]]') +
         '.sort((e,t)=>e.name.localeCompare(t.name))');
  // Preserve the standard editor for every other input and service.
  change('var tz=e.i(33814);function tH(',
    'var tz=e.i(33814);const Raman06=(' + ramanInputs.toString() + ')(i,' +
    JSON.stringify(PROJECT) + ',' + JSON.stringify(broker) + ');function tH(');
  change('projectId:n,inputs:b,outputs:p,parentsOutputs:f,parentNodes:d',
    'projectId:n,inputs:Raman06.scope(n,t,b),outputs:p,parentsOutputs:f,parentNodes:d');
  change('children:i.length>0?(0,r.jsx)(u.Stack,{my:"sm",mr:"md",children:i.map(',
    'children:i.length>0?(0,r.jsx)(i[0]?.ramanService?Raman06.Panel:i.some(f=>f.ramanAdvanced)?Raman06.TrainingPanel:u.Stack,{' +
    '...i[0]?.ramanService?{service:i[0].ramanService,inputData:i[0].ramanInputData}:{my:"sm",mr:"md"},children:i.map(');
  change('gap:3,children:[(0,r.jsx)(tU,{ioData:a}),t?',
    'gap:3,children:[a.ramanService||a.ramanAdvanced||a.ramanChoices?null:(0,r.jsx)(tU,{ioData:a}),t?');
  // An upstream string (for example data_id) makes iHub default to an empty
  // upstream selector on every string input. Keep existing explicit mappings.
  const upstream = '?(0,r.jsxs)(u.Stack,{gap:4,children:[(0,r.jsx)(tj,{ariaLabel:b,value:y,';
  change(':v'+upstream,':v&&(!(a.ramanChoices||a.ramanAdvanced)||x)'+upstream);
  const field = 'function tq({ioData:e,value:t,onChange:n,onCommit:i,disabled:a,"aria-label":o}){';
  change(field,field+'if(e.ramanService)return(0,r.jsx)(Raman06.Field,{path:e.path,value:t,onChange:n,onCommit:i,disabled:a});'+
    'if(e.ramanAdvanced)return(0,r.jsx)(Raman06.Advanced,{value:t,onChange:n,onCommit:i,disabled:a});'+
    'if(e.ramanChoices)return(0,r.jsx)(Raman06.Choice,{choices:e.ramanChoices,value:t,onChange:n,onCommit:i,disabled:a,label:o});');
  return out;
}

async function test(broker) {
  const p = PROJECT === '00000000-0000-4000-8000-000000000001';
  const other = PROJECT === PCL;
  assert(p && !other);
  let activeTab = 'Data';
  const {scope,matchDirectory,Choice,Advanced,optionsFrom,editOptions} = ramanInputs({createContext:()=>null,
    useState:()=>[activeTab,v=>{activeTab=v;}],
    createElement:(tag,props,...items)=>({tag,props,items})},PROJECT,broker);
  const bytes = new TextEncoder().encode('{"session_id":"Scan 06"}');
  const directory = {name:'Scan 06',async getFileHandle(key) {
    assert.equal(key, 'completion.json');
    return {getFile:async()=>({size:bytes.length,arrayBuffer:async()=>bytes.buffer})};
  }};
  const catalog = {sessions:[directory.name],database:[],completion_sha256:{[directory.name]:sha(bytes)}};
  assert.deepEqual(await matchDirectory(directory,catalog),{name:directory.name});
  assert((await matchDirectory({...directory,name:'Unknown'},catalog)).error);
  assert((await matchDirectory(directory,{...catalog,database:[directory.name]})).error);
  assert((await matchDirectory(directory,{...catalog,completion_sha256:{}})).error);
  bytes[0]=0;
  assert((await matchDirectory(directory,catalog)).error);
  const fields = ['truth','session_id','truth_2','session_id_2','session_id_3','truth_3'].map(path=>({path}));
  const mlNode = {endpoint:'pure_compare',capability:{name:'Machine_Learning',service_id:18,broker_id:Number(broker)}};
  assert.equal(scope(PROJECT,mlNode,fields)[0].ramanService,18);
  assert.equal(scope(PROJECT,mlNode,fields)[0].ramanInputData,false);
  const dataNode = {...mlNode,endpoint:'input_data'};
  const dataFields = scope(PROJECT,dataNode,fields);
  assert(dataFields.every(f => f.ramanService === 18 && f.ramanInputData));
  assert.deepEqual(dataFields.map(f=>f.path),['session_id','truth','session_id_2','truth_2','session_id_3','truth_3']);
  assert.equal(scope(PCL,dataNode,fields),fields);
  assert.equal(scope(PROJECT,{...dataNode,capability:{...dataNode.capability,broker_id:1}},fields),fields);
  assert.equal(scope(PROJECT,{...dataNode,endpoint:'analysis_cnn'},fields),fields);
  assert.equal(scope(PROJECT,dataNode,[...fields,{path:'extra'}]).length,7);
  assert(fields.every(f=>!('ramanService' in f)));
  {
    const options = ['Review','Retrain'];
    const node = {...mlNode,endpoint:'train_models'};
    const original = [{path:'data_id'},{path:'mode'},{path:'model'},{path:'advanced'}].map(f=>Object.freeze(f));
    const [link,choice,extra,advanced] = scope(PROJECT,node,original);
    assert.equal(link,original[0]);
    assert.equal(extra,original[2]);
    assert.equal(advanced.ramanAdvanced,true);
    assert.equal(original[3].ramanAdvanced,undefined);
    assert.deepEqual(choice.ramanChoices,options);
    assert.equal(scope(PCL,node,original),original);
    assert.equal(scope(PROJECT,{...node,capability:{...node.capability,broker_id:1}},original),original);
    assert.equal(scope(PROJECT,{...node,capability:{...node.capability,name:'Portable_Raman'}},original),original);
    assert.equal(scope(PROJECT,{...node,endpoint:'baseline_deepcnn'},original),original);
    const events = [];
    const select = Choice({choices:choice.ramanChoices,value:'',label:'Mode',
      onChange:v=>events.push(v),onCommit:()=>events.push('saved')}).items[1];
    assert.equal(select.tag,'select');
    assert.equal(select.props.value,options[0]);
    assert.deepEqual(select.items.filter(Boolean).map(o=>o.props.value),options);
    assert.deepEqual(events,[]);
    select.props.onChange({currentTarget:{value:options[1]}});
    assert.deepEqual(events,[options[1],'saved']);
    const readonly = Choice({choices:options,value:options[1],disabled:true,label:'Mode'}).items[1];
    assert.equal(readonly.props.value,options[1]);
    assert.equal(readonly.props.disabled,true);
    assert.deepEqual(optionsFrom(''),{});
    for(const bad of ['[1]','{','{"bogus":1}','{"seed":[]}','{"__proto__":"x"}'])
      assert.equal(optionsFrom(bad),null);
    assert.equal(editOptions({gamma:0.2},'kernel','linear'),'{"kernel":"linear"}');
    assert.equal(editOptions({seed:1},'seed',42),'');
    const matches = (el,fn)=>!el?.tag ? [] : [
      ...(fn(el)?[el]:[]), ...el.items.flatMap(child=>matches(child,fn))];
    let draft = '', commits = 0;
    const render = (disabled=false)=>Advanced({value:draft,disabled,
      onChange:v=>{draft=v;},onCommit:()=>{commits++;}});
    assert.equal(render().tag,'details');
    assert(!render().props.open);
    const input = name=>matches(render(),el=>el.props?.['aria-label']===name)[0].props;
    const update = (name,value)=>input(name).onChange({currentTarget:{value}});
    const number = (name,value)=>{
      update(name,value);
      input(name).onBlur({currentTarget:{value,validity:{badInput:false},checkValidity:()=>true}});
    };
    assert.equal(input('Normalization').value,'minmax');
    assert.equal(input('Grid split').value,'original');
    assert.equal(input('Random seed').value,42);
    assert.equal(draft,'');
    assert.equal(commits,0);
    update('Normalization','l2');
    number('Random seed','7');
    update('Settings group','PCA-SVM');
    assert.equal(input('PCA components').value,20);
    assert.equal(input('Kernel').value,'rbf');
    update('Gamma','custom');
    number('Gamma value','0.2');
    assert.equal(optionsFrom(draft).gamma,0.2);
    update('Kernel','linear');
    assert(!Object.hasOwn(optionsFrom(draft),'gamma'));
    for(const net of ['CNN','Transformer']){
      update('Settings group',net);
      assert.equal(input('Learning rate').value,0.0007);
      assert.equal(input('Max epochs').value,30);
      assert.equal(input('Batch size').value,64);
      number('Max epochs',net==='CNN'?'2':'3');
    }
    update('Settings group','Rejection');
    assert.equal(input('Water quantile').value,0.99);
    number('Dye similarity','0');
    assert.deepEqual(optionsFrom(draft),{normalization:'l2',seed:7,kernel:'linear',
      cnn_epochs:2,transformer_epochs:3,dye_similarity:0});
    assert.equal(commits,8);
    assert(matches(render(true),el=>['input','button'].includes(el.tag)).every(el=>el.props.disabled));
    matches(render(),el=>el.tag==='button')[0].props.onClick();
    assert.equal(draft,'');
    assert.equal(commits,9);
  }
  const menu = names => ({...mlNode.capability,endpoints_schema:{
    endpoints:Object.freeze(Object.fromEntries(names.map(name=>[name,{}])))
  }});
  const current = menu(['train_models','pure_compare','baseline_svm','baseline_transformer','analysis_transformer',
    'input_data','cnn','analysis_cnn','analysis_pca_svm','baseline_deepcnn','training_data']);
  const full = Object.keys(current.endpoints_schema.endpoints).sort((a,b)=>a.localeCompare(b));
  assert.deepEqual(menuEndpoints(p,broker,current),['input_data','train_models','analysis_pca_svm',
    'analysis_cnn','analysis_transformer','baseline_svm','baseline_deepcnn','baseline_transformer']);
  assert.deepEqual(menuEndpoints(p,broker,menu(['analysis_cnn','cnn','input_data'])),['input_data','analysis_cnn']);
  assert.deepEqual(menuEndpoints(p,broker,menu(['pure_compare','cnn'])),['cnn','pure_compare']);
  assert.deepEqual(menuEndpoints(other,broker,current),full);
  assert.deepEqual(menuEndpoints(p,broker,{...current,broker_id:1}),full);
  assert.deepEqual(menuEndpoints(p,broker,{...current,name:'Portable_Raman'}),full);
  assert.equal(scope(PCL,mlNode,fields),fields);
  assert.equal(scope(PROJECT,{...mlNode,endpoint:'auto_focus'},fields),fields);
  assert.equal(scope(PROJECT,mlNode,fields.slice(0,2)).length,2);
  const b = [{id:1}, {id:Number(broker)}, {id:29}];
  if (broker === '29') b[2] = {id:30};
  const ebl = {brokerId:1,capabilityName:'EBL_Automation'};
  const raman = {brokerId:Number(broker),capabilityName:'Portable_Raman'};
  const stray = {brokerId:broker,capabilityName:'EBL_Digital_Twin'};
  const unrelated = {brokerId:b[2].id,capabilityName:'Other'};
  const old = {brokerId:1,capabilityName:'Portable_Raman'};
  const globus = {brokerId:Number(broker),capabilityName:'Globus_Transfer'};
  const ml = {brokerId:Number(broker),capabilityName:'Machine_Learning'};
  const externalMl = {brokerId:1,capabilityName:'Machine_Learning'};
  const all = Object.freeze([ebl,raman,globus,ml,old,stray,unrelated,externalMl]);
  assert.deepEqual(launcherRows(p,broker,all), [raman,globus,ml]);
  assert.deepEqual(launcherRows(other,broker,all), [ebl,old,unrelated,externalMl]);
  assert.deepEqual(launcherRows(p,broker,[ebl,old]), []);
  assert.deepEqual(brokerOptions(p,broker,b), [b[1]]);
  assert.deepEqual(brokerOptions(other,broker,b), [b[0],b[2]]);
  assert.equal(brokerOptions(p,broker,undefined), undefined);
  const empty = {selected_broker_id:'1',task_groups:[{tasks:[]}]};
  assert.equal(selectedBroker(p,broker,empty), broker);
  assert.equal(selectedBroker(p,broker,{task_groups:[]}), broker);
  assert.equal(selectedBroker(other,broker,empty), '1');
  assert.equal(selectedBroker(other,broker,{}), null);
  assert.equal(selectedBroker(p,broker,{...empty,task_groups:[{tasks:[{id:9}]}]}), '1');
  const svc = [{name:'portable-raman',broker_id:Number(broker)},
               {name:'ebl-automation',broker_id:1},{name:'ald',broker_id:broker}];
  svc.push({name:'raman-globus-transfer',broker_id:broker},{name:'globus-transfer',broker_id:1});
  svc.push({name:'raman-machine-learning',broker_id:broker},{name:'raman-machine-learning',broker_id:1});
  const local = services(p,broker,broker,svc);
  assert.deepEqual(local, [svc[0],svc[3],svc[5]]);
  assert.deepEqual(local.map(row=>serviceLabel(p,broker,row)), ['PORTABLE RAMAN','GLOBUS TRANSFER','MACHINE LEARNING']);
  assert.equal(serviceLabel(other,broker,svc[6]), 'RAMAN MACHINE LEARNING');
  assert.deepEqual(services(p,broker,'1',svc), []);
  assert.equal(services(other,broker,'1',svc), svc);
  assert.deepEqual(services(other,broker,broker,svc), []);
  const caps = [{name:'Portable_Raman',broker_id:broker},{name:'EBL'}, {name:'Portable_Raman',broker_id:1}];
  caps.push({name:'Globus_Transfer',broker_id:broker},{name:'Globus_Transfer',broker_id:1});
  caps.push({name:'Machine_Learning',broker_id:broker},{name:'Machine_Learning',broker_id:1});
  assert.deepEqual(capabilities(p,broker,caps), [caps[0],caps[3],caps[5]]);
  assert.equal(capabilities(other,broker,caps), caps);
  assert.throws(()=>replaceOne('a','b','x'));
  assert.throws(()=>replaceOne('aa','a','x'));
  console.log('Passed project, broker, service, capability and blank campaign checks for Portable and PCL.');
}

function checked(file, expected) {
  const bytes = fs.readFileSync(file);
  assert.equal(sha(bytes), expected, 'Unexpected UI file ' + file);
  return bytes.toString('utf8');
}

function build(dir, broker, install) {
  const chunks = path.join(dir, 'static', 'chunks');
  const sourceDir = !install && !fs.existsSync(chunks) ? dir : chunks;
  const newFiles = new Map();
  const names = new Map();
  for (const [name, digest] of Object.entries(ASSETS)) {
    const source = checked(path.join(sourceDir, name), digest);
    const text = transform(name, source, broker);
    assert(text.includes(PROJECT));
    assert(!text.includes(PCL));
    new Script(text, { filename:name }); // Parse only, no module evaluation.
    const version = 'pr' + sha(text).slice(0,11) + '.js';
    assert.equal(version.length, name.length);
    assert(!fs.existsSync(path.join(sourceDir,version)));
    names.set(name,version);
    newFiles.set(path.join(sourceDir,version),text);
  }
  assert.equal(newFiles.size, 3);
  const expected = new Map([[LAUNCHER,3], ['01i_mm9fapao0.js',12], ['0av-kp-lryb.-.js',18]]);
  for (const [ref,digest] of Object.entries(REFERENCES)) {
    const file = path.join(dir,'server','app',ref);
    const original = checked(file,digest);
    let next = original;
    for (const [name,version] of names) {
      expected.set(name,expected.get(name)-(next.split(name).length-1));
      next = next.replaceAll(name,version);
    }
    assert.notEqual(next,original);
    assert.equal(Buffer.byteLength(next),Buffer.byteLength(original));
    if (file.endsWith('.js')) new Script(next,{filename:file});
    newFiles.set(file,next);
  }
  for (const [name,count] of expected) assert.equal(count,0,'Reference count mismatch for '+name);
  if (install) {
    // Only write in a Docker build layer, after all checks have succeeded.
    for (const [file,text] of newFiles) {
      fs.writeFileSync(file,text,{mode:0o644});
      checked(file,sha(text));
    }
  }
  console.log(install ? 'Installed and verified assets.' : 'Checked all inputs and transformed assets.');
  for (const [from,to] of names) console.log(from,'->',to);
}

const [mode, dir, id] = process.argv.slice(2);
assert(['--check','--install'].includes(mode));
assert(/^[1-9][0-9]*$/.test(id) && Number.isSafeInteger(Number(id)) && Number(id)>1,
       'Provide the private Portable Raman broker ID, separate from shared broker 1.');
if (mode === '--install') assert.equal(dir,'/app/apps/frontend/hub/.next');
test(id).then(()=>build(dir,id,mode === '--install')).catch(err=>{
  console.error(err);
  process.exitCode=1;
});
