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
  change('function R({service:e,optimizerServiceId:n,',
         'function R({stationProject,service:e,optimizerServiceId:n,');
  change('e.name.replaceAll("-"," ").toUpperCase()', inline(serviceLabel, 'stationProject', 'e'));
  change('m=[...g??[],...w??[]].sort((e,t)=>e.name.localeCompare(t.name))',
         'm=' + inline(capabilities, 'stationProject', '[...g??[],...w??[]]') +
         '.sort((e,t)=>e.name.localeCompare(t.name))');
  return out;
}

function test(broker) {
  const p = PROJECT === '00000000-0000-4000-8000-000000000001';
  const other = PROJECT === PCL;
  assert(p && !other);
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
  // The editor discovers operations from endpoint metadata. Only a direct
  // Auto Focus -> Transfer wire uses the legacy browser-generated focus_id.
  const names = ['open_controller','calibration','auto_focus','line_scan','grid_scan'];
  const portable = {...caps[0], endpoints_schema:{endpoints:Object.fromEntries(names.map(op=>[op,{}]))}};
  const [menu] = capabilities(p,broker,[portable]);
  assert.deepEqual(Object.keys(menu.endpoints_schema.endpoints),names);
  const chain = ops => {
    const tasks = ops.map((op,i) => {
      const metadata = op === 'globus_transfer' ? caps[3] : portable;
      return {id:op, hierarchy:'capability', operation_id:op, capability:metadata.name,
              capability_metadata:metadata, task_dependencies:i ? [ops[i-1]] : []};
    });
    const ui_edges = ops.slice(1).map((target,i) => ({
      source:ops[i], target, sourceHandle:'output-right', targetHandle:'input-left',
      data:{isDependencyEdge:true, data_mapping:[]}
    }));
    return {task_groups:[{tasks,ui_edges}]};
  };
  for (const scan of ['line_scan','grid_scan']) {
    const doc = chain(['calibration','auto_focus',scan,'globus_transfer']);
    const original = structuredClone(doc);
    const run = bindFocusTransfer(p,broker,broker,doc,()=>assert.fail('Paired upload to focus instead of scan'));
    assert.deepEqual(run,original);
    assert.deepEqual(doc,original);
  }
  const direct = chain(['auto_focus','globus_transfer']);
  const paired = bindFocusTransfer(p,broker,broker,direct,()=> 'test-link');
  for (const node of paired.task_groups[0].tasks) assert.equal(node.manual_input_values.focus_id,'test-link');
  for (const node of direct.task_groups[0].tasks) assert.equal(node.manual_input_values,undefined);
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
test(id);
build(dir,id,mode === '--install');
