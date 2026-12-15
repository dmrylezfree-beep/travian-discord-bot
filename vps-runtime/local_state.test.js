import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {readState,saveState} from './local_state.js';
import {localSyncWorker} from './local_sync_worker.js';
import {makeSqliteQueue} from './sqlite_queue.js';
test('Node and Python share durable state; concurrent settings survive',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'travian-state-'));process.env.DEFENCE_DATA_DIR=dir;
 const path='data/defence/discord_players.json';
 try {
  const a=await readState(path),b=await readState(path);
  a.data.a={troops:1};b.data.b={troops:2};
  await Promise.all([saveState(path,a.data,a.sha),saveState(path,b.data,b.sha)]);
  assert.deepEqual((await readState(path)).data,{a:{troops:1},b:{troops:2}});
  await assert.rejects(()=>readState('../secret'));
 }finally{await rm(dir,{recursive:true,force:true});}
});
test('Telegram sync survives queue restart and retries failure',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'travian-sync-'));let now=0,attempts=0;
 const worker=localSyncWorker({},async()=>{if(++attempts===1)throw Error('offline');});
 let q=makeSqliteQueue(worker,{},join(dir,'q.sqlite'),{now:()=>now});
 try{
  await q.binding.send({type:'telegram_sync'});await q.stop();
  q=makeSqliteQueue(worker,{},join(dir,'q.sqlite'),{now:()=>now});
  await q.run();assert.equal(q.size,1);now=61000;await q.run();assert.equal(q.size,0);assert.equal(attempts,2);
 }finally{await q.stop();await rm(dir,{recursive:true,force:true});}
});

import worker,{parseServerTime,formatServerTime,queueDiscordExpiry,reconcileDefenceRequests} from './defence-worker.js';
test('game time follows London summer/winter offsets; expiry has no extra delay',async()=>{
 const oldNow=Date.now;Date.now=()=>Date.parse('2026-10-17T10:59:00Z');
 try{
  for(const [value,expected] of [['2026-01-17 12:00:00','2026-01-17T12:00:00Z'],['2026-10-17 12:00:00','2026-10-17T11:00:00Z']]){
   assert.equal(parseServerTime(value),Date.parse(expected));
   assert.equal(formatServerTime(parseServerTime(value)),value);
  }
  const sent=[];await queueDiscordExpiry({DEFENCE_REMINDERS:{send:async(...args)=>sent.push(args)}},{id:13,attack_time:'2026-10-17 12:00:00'});
  assert.equal(sent[0][0].reminder_at,'2026-10-17 12:00:00');assert.equal(sent[0][1].delaySeconds,60);
 }finally{Date.now=oldNow;}
});
test('expiry reconciles existing Discord threads, retries committed expiry, and retains future Telegram requests',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'travian-expiry-'));const oldDir=process.env.DEFENCE_DATA_DIR;
 const oldFetch=globalThis.fetch,oldNow=Date.now;process.env.DEFENCE_DATA_DIR=dir;
 let now=Date.parse('2026-10-17T10:30:00Z'),archived=false,failArchive=false,syncs=0,acks=0,retries=0;
 let centre='',calls=0,cardBody;Date.now=()=>now;
 const q={id:13,status:'active',attack_time:'2026-10-17 12:00:00',target_x:13,target_y:3,required_def:1000,collected_def:0};
 const author={id:'1555623257724682402'};
 const env={DISCORD_BOT_TOKEN:'fixture',LOCAL_SYNC:async()=>{syncs++;}};
 globalThis.fetch=async(url,options={})=>{
  calls++;assert.ok(String(url).startsWith('https://discord.com/api/v10/'));
  const path=String(url).split('/api/v10')[1],method=options.method||'GET';
  const thread={id:'thread',name:'🛡 DEF #13 — 13|3',thread_metadata:{archived}};
  let data;
  if(path.endsWith('/roles'))data=[];
  else if(path.endsWith('/threads/active'))data={threads:archived?[]:[thread]};
  else if(path.includes('/threads/archived/public'))data={threads:archived?[thread]:[]};
  else if(path.endsWith('/pins')&&method==='GET')data=[{id:'centre',author,content:'🛡 **WORLD Defence**'}];
  else if(path.endsWith('/messages/centre')&&method==='PATCH'){centre=JSON.parse(options.body).content;data={id:'centre'};}
  else if(path.endsWith('/pins/centre')&&method==='PUT')data={};
  else if(path==='/channels/thread/messages?limit=50')data=[{id:'card',author,content:'🛡 **DEFENCE REQUEST #13'}];
  else if(path==='/channels/thread/messages/card'&&method==='PATCH'){cardBody=JSON.parse(options.body);data={id:'card'};}
  else if(path==='/channels/thread'&&method==='PATCH'){
   if(failArchive)return new Response('fixture unavailable',{status:503});
   archived=JSON.parse(options.body).archived;data={id:'thread'};
  }else throw Error('Unexpected external request: '+method+' '+path);
  return Response.json(data);
 };
 const message=()=>({body:{kind:'discord_request_expiry',request_id:13},ack(){acks++;},retry(){retries++;}});
 try{
  await saveState('data/defence/requests.json',[q],[]);
  let signature=await reconcileDefenceRequests(env);
  assert.match(centre,/#13/);assert.equal((await readState('data/defence/requests.json')).data[0].status,'active');
  const previousCalls=calls;signature=await reconcileDefenceRequests(env,signature);assert.equal(calls,previousCalls);
  now=Date.parse('2026-10-17T11:00:00Z');failArchive=true;
  await assert.rejects(()=>reconcileDefenceRequests(env,signature));
  assert.equal((await readState('data/defence/requests.json')).data[0].status,'expired');assert.equal(archived,false);
  await worker.queue({messages:[message()]},env);assert.equal(retries,1);assert.equal(acks,0);
  failArchive=false;await worker.queue({messages:[message()]},env);
  assert.equal(acks,1);assert.equal(archived,true);assert.deepEqual(cardBody.components,[]);assert.match(cardBody.content,/EXPIRED/);
  signature=await reconcileDefenceRequests(env,signature);assert.ok(syncs>0);assert.doesNotMatch(centre,/#13/);
  const doneCalls=calls;await reconcileDefenceRequests(env,signature);assert.equal(calls,doneCalls);
  // Missing queue job: periodic reconciliation alone expires and archives.
  const state=await readState('data/defence/requests.json');state.data[0].status='active';await saveState('data/defence/requests.json',state.data,state.sha);archived=false;
  await reconcileDefenceRequests(env);assert.equal(archived,true);assert.equal((await readState('data/defence/requests.json')).data[0].status,'expired');
 }finally{
  globalThis.fetch=oldFetch;Date.now=oldNow;
  if(oldDir===undefined)delete process.env.DEFENCE_DATA_DIR;else process.env.DEFENCE_DATA_DIR=oldDir;
  await rm(dir,{recursive:true,force:true});
 }
});

test('Telegram request-sync retries preserve one committed request and its contributions',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'travian-confirm-'));const oldDir=process.env.DEFENCE_DATA_DIR;process.env.DEFENCE_DATA_DIR=dir;
 const oldFetch=globalThis.fetch;globalThis.fetch=async()=>{throw Error('fixture external calls disabled');};
 const env={TELEGRAM_BOT_TOKEN:'fixture',DEFENCE_REMINDERS:{send:async()=>{}}};const background=[];
 const ctx={waitUntil(p){background.push(Promise.resolve(p).catch(()=>{}));}};
 const incoming={id:null,submission_key:'telegram:-100:111:55',requester_id:55,target_x:15,target_y:3,attack_time:'2030-01-02 22:00:00',required_def:2000,status:'active'};
 const submit=async()=>{
  const response=await worker.fetch(new Request('http://127.0.0.1/discord/request-sync',{method:'POST',headers:{Authorization:'Bearer fixture','Content-Type':'application/json'},body:JSON.stringify({request:incoming})}),env,ctx);
  assert.equal(response.status,200);return response.json();
 };
 try{
  const first=await submit();const current=await readState('data/defence/requests.json');current.data[0].contributions=[{user_id:99,def_points:100}];current.data[0].collected_def=100;await saveState('data/defence/requests.json',current.data,current.sha);
  const second=await submit();assert.equal(first.request.id,second.request.id);assert.equal(second.request.collected_def,100);
  const saved=await readState('data/defence/requests.json');assert.equal(saved.data.length,1);assert.equal(saved.data[0].contributions.length,1);
  await Promise.allSettled(background);
 }finally{globalThis.fetch=oldFetch;if(oldDir===undefined)delete process.env.DEFENCE_DATA_DIR;else process.env.DEFENCE_DATA_DIR=oldDir;await rm(dir,{recursive:true,force:true});}
});

import {targetLink,defenceMentionRoles} from './defence-worker.js';
test('target links point to the current world and validate coordinates',()=>{
 assert.equal(targetLink({target_x:-15,target_y:3}),'[-15|3](https://ts8.x1.asia.travian.com/karte.php?x=-15&y=3)');
 for(const q of [{target_x:null,target_y:3},{target_x:201,target_y:0},{target_x:'[bad]',target_y:3}])assert.equal(targetLink(q),'—');
});
test('defence alerts select all four requested roles without unrelated mentions',()=>{
 const selected=defenceMentionRoles([{id:'4',name:'Defender'},{id:'5',name:'Everyone Else'},{id:'2',name:' MANAGER '},{id:'1',name:'Leader'},{id:'3',name:'attacker'}]);
 assert.deepEqual(selected.map(r=>r.id),['1','2','3','4']);
});
test('concurrent request refreshes create one thread, card and role notification',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'travian-mentions-'));const oldDir=process.env.DEFENCE_DATA_DIR,oldFetch=globalThis.fetch;process.env.DEFENCE_DATA_DIR=dir;
 let thread=false,card=false,threadCreates=0,cardCreates=0;const pings=[];let centre='',starter='',cardContent='';const author={id:'1555623257724682402'};
 const q={id:9,status:'active',target_x:-15,target_y:3,attack_time:'2031-01-02 12:00:00',required_def:1000,collected_def:0};
 globalThis.fetch=async(url,options={})=>{
  assert.ok(String(url).startsWith('https://discord.com/api/v10/'));const path=String(url).split('/api/v10')[1],method=options.method||'GET';const body=options.body?JSON.parse(options.body):{};let result;
  if(path.endsWith('/roles'))result=['Leader','Manager','Attacker','Defender','Other'].map((name,i)=>({id:String(i+1),name}));
  else if(path.endsWith('/threads/active'))result={threads:thread?[{id:'thread',name:'🛡 DEF #9 — -15|3',thread_metadata:{archived:false}}]:[]};
  else if(path.includes('/threads/archived/public'))result={threads:[]};
  else if(path.endsWith('/pins')&&method==='GET')result=[{id:'centre',author,content:'🛡 **WORLD Defence**'}];
  else if(path.endsWith('/messages/centre')&&method==='PATCH'){centre=body.content;result={id:'centre'};}
  else if(path.endsWith('/pins/centre')&&method==='PUT')result={};
  else if(path==='/channels/1430982180401578153/messages'&&method==='POST'){starter=body.content;result={id:'starter'};}
  else if(path.endsWith('/messages/starter/threads')&&method==='POST'){threadCreates++;thread=true;result={id:'thread'};}
  else if(path==='/channels/thread/messages'&&method==='POST'){
   if(body.content.includes('<@&'))pings.push(body);else{cardCreates++;await new Promise(resolve=>setTimeout(resolve,30));card=true;cardContent=body.content;}result={id:'card'};
  }else if(path==='/channels/thread/messages?limit=50')result=card?[{id:'card',author,content:'🛡 **DEFENCE REQUEST #9'}]:[];
  else if(path==='/channels/thread/messages/card'&&method==='PATCH'){cardContent=body.content;result={id:'card'};}
  else throw Error('Unexpected external operation '+method+' '+path);
  return Response.json(result);
 };
 try{
  await saveState('data/defence/requests.json',[q],[]);const env={DISCORD_BOT_TOKEN:'fixture',LOCAL_SYNC:async()=>{}};
  const [signature]=await Promise.all([reconcileDefenceRequests(env),reconcileDefenceRequests(env),reconcileDefenceRequests(env)]);await reconcileDefenceRequests(env,signature);await reconcileDefenceRequests(env);
  assert.equal(threadCreates,1);assert.equal(cardCreates,1);
  assert.equal(pings.length,1);assert.deepEqual(pings[0].allowed_mentions,{parse:[],roles:['1','2','3','4']});
  assert.equal(pings[0].content.startsWith('<@&1> <@&2> <@&3> <@&4>'),true);
  for(const content of [centre,starter,cardContent])assert.ok(content.includes(targetLink(q)));
 }finally{globalThis.fetch=oldFetch;if(oldDir===undefined)delete process.env.DEFENCE_DATA_DIR;else process.env.DEFENCE_DATA_DIR=oldDir;await rm(dir,{recursive:true,force:true});}
});

import {spawn} from 'node:child_process';
import {withDiscordSyncLock} from './local_state.js';
test('Discord refresh lock excludes separate Node processes and releases after errors',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'travian-discord-lock-'));const oldDir=process.env.DEFENCE_DATA_DIR;process.env.DEFENCE_DATA_DIR=dir;
 const code=`import {withDiscordSyncLock} from ${JSON.stringify(new URL('./local_state.js',import.meta.url).href)};
 import {open,unlink} from 'node:fs/promises';
 for(let i=0;i<4;i++)await withDiscordSyncLock(async()=>{
  const guard=process.env.DEFENCE_DATA_DIR+'/exclusive';const file=await open(guard,'wx');
  try{await new Promise(resolve=>setTimeout(resolve,30));}finally{await file.close();await unlink(guard);}
 });`;
 const run=()=>new Promise((resolve,reject)=>{
  const child=spawn(process.execPath,['--input-type=module','-e',code],{stdio:'ignore'});
  child.on('error',reject);child.on('close',exit=>exit===0?resolve():reject(Error('Concurrent lock failed')));
 });
 try{
  await Promise.all([run(),run()]);
  await assert.rejects(()=>withDiscordSyncLock(async()=>{throw Error('fixture failure');}),/fixture failure/);
  assert.equal(await withDiscordSyncLock(async()=>42),42);
 }finally{if(oldDir===undefined)delete process.env.DEFENCE_DATA_DIR;else process.env.DEFENCE_DATA_DIR=oldDir;await rm(dir,{recursive:true,force:true});}
});

import {discordGuidePage,handleDiscordInteraction} from './defence-worker.js';
test('English and Japanese tutorials page privately without network or state writes',async()=>{
 const oldFetch=globalThis.fetch;globalThis.fetch=async()=>{throw Error('Tutorial must not call external APIs');};
 const base={type:3,guild_id:'1430982178074005507',channel_id:'1430982180401578153',member:{user:{id:'fixture'}}};
 try{
  for(const l of ['en','ja']){
   const opened=await (await handleDiscordInteraction({...base,data:{custom_id:'def_guide_open_'+l}},{},{})).json();
   assert.equal(opened.type,4);assert.equal(opened.data.flags,64);assert.match(opened.data.content,/1\/8/);
   for(let n=0;n<8;n++){
    const response=await (await handleDiscordInteraction({...base,data:{custom_id:'def_guide_page_'+n+'_'+l}},{},{})).json();
    assert.equal(response.type,7);assert.deepEqual(response.data,discordGuidePage(n,l));assert.ok(response.data.content.length<2000);
    const buttons=response.data.components.flatMap(row=>row.components);assert.ok(buttons.some(b=>b.custom_id==='def_guide_home_'+l));
    assert.equal(buttons.some(b=>b.custom_id==='def_guide_page_'+(n+1)+'_'+l),n<7);
    assert.equal(buttons.some(b=>b.custom_id==='def_guide_page_'+(n-1)+'_'+l),n>0);
   }
  }
 }finally{globalThis.fetch=oldFetch;}
});
test('tutorial exit restores registration or personal menu with Discord component limits',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'travian-guide-'));const oldDir=process.env.DEFENCE_DATA_DIR,oldFetch=globalThis.fetch;process.env.DEFENCE_DATA_DIR=dir;
 globalThis.fetch=async()=>{throw Error('Menu must not send messages');};
 const base={type:3,guild_id:'1430982178074005507',channel_id:'1430982180401578153',member:{user:{id:'123'},permissions:'8192'},data:{custom_id:'def_guide_home_en'}};
 const check=components=>{assert.ok(components.length<=5);for(const row of components){assert.ok(row.components.length>0&&row.components.length<=5);}};
 try{
  let r=await (await handleDiscordInteraction(base,{},{})).json();assert.equal(r.type,7);check(r.data.components);
  assert.ok(r.data.components.flatMap(row=>row.components).some(b=>b.custom_id==='def_guide_open_en'));
  await saveState('data/defence/discord_players.json',{'123':{travian_uid:1,player_name:'Fixture',language:'ja',villages:[]}},{});
  const qs=Array.from({length:5},(_,n)=>({id:n+1,status:'active',attack_time:'2035-01-01 12:00:00',requester_id:'123',requester_platform:'discord',target_x:1,target_y:2,required_def:1000,collected_def:0}));
  await saveState('data/defence/requests.json',qs,[]);
  r=await (await handleDiscordInteraction(base,{},{})).json();assert.equal(r.type,7);check(r.data.components);
  const buttons=r.data.components.flatMap(row=>row.components);assert.ok(buttons.some(b=>b.custom_id==='def_guide_open_ja'));
  assert.ok(buttons.some(b=>b.custom_id==='def_create_ja'));assert.ok(buttons.some(b=>b.custom_id==='def_delete_menu_ja'));
 }finally{globalThis.fetch=oldFetch;if(oldDir===undefined)delete process.env.DEFENCE_DATA_DIR;else process.env.DEFENCE_DATA_DIR=oldDir;await rm(dir,{recursive:true,force:true});}
});

import {reminderInstant} from './defence-worker.js';
test('London DST gaps and repeated clock times cannot silently choose the wrong hour',()=>{
 for(const value of ['2026-03-29 01:30:00','2026-10-25 01:30:00','2026-02-30 12:00:00'])assert.ok(Number.isNaN(parseServerTime(value)));
 assert.equal(parseServerTime('2026-03-29 02:30:00'),Date.parse('2026-03-29T01:30:00Z'));
 assert.equal(formatServerTime(Date.parse('2026-10-25T01:30:00Z')),'2026-10-25 01:30:00');
 const exact=Date.parse('2026-10-25T01:25:00Z');
 assert.equal(reminderInstant({reminder_at:'2026-10-25 01:25:00',reminder_at_ms:exact}),exact);
 assert.equal(reminderInstant({reminder_at:'2026-10-21 16:47:51'}),Date.parse('2026-10-21T15:47:51Z'));
});

test('overfill sync preserves full multi-village pledge and is idempotent',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'travian-overfill-')),oldDir=process.env.DEFENCE_DATA_DIR,oldFetch=globalThis.fetch;
 process.env.DEFENCE_DATA_DIR=dir;globalThis.fetch=async()=>{throw Error('fixture external calls disabled');};
 const background=[],env={TELEGRAM_BOT_TOKEN:'fixture'},ctx={waitUntil(p){background.push(Promise.resolve(p).catch(()=>{}));}};
 const original={id:77,status:'active',required_def:1000,collected_def:900,attack_time:'2030-01-02 22:00:00',contributions:[{telegram_id:1,def_points:900,created_at:'first'}]};
 const plan=[{village:'1|2',def_points:150,reminder_at:'2030-01-02 20:00:00'},{village:'3|4',def_points:100,reminder_at:'2030-01-02 21:00:00'}];
 const incoming={...original,status:'closed',contributions:[...original.contributions,{telegram_id:2,created_at:'second',def_points:250,plan}]};
 try{
  await saveState('data/defence/requests.json',[original],[]);
  for(let i=0;i<2;i++){
   const response=await worker.fetch(new Request('http://localhost/discord/request-sync',{method:'POST',headers:{Authorization:'Bearer fixture','Content-Type':'application/json'},body:JSON.stringify({request:incoming})}),env,ctx);
   assert.equal(response.status,200);await response.json();
   const saved=(await readState('data/defence/requests.json')).data[0];
   assert.equal(saved.collected_def,1150);assert.equal(saved.status,'closed');assert.equal(saved.contributions.length,2);assert.deepEqual(saved.contributions[1].plan,plan);
  }
 }finally{await Promise.allSettled(background);globalThis.fetch=oldFetch;if(oldDir===undefined)delete process.env.DEFENCE_DATA_DIR;else process.env.DEFENCE_DATA_DIR=oldDir;await rm(dir,{recursive:true,force:true});}
});

import {saveDiscordPledge} from './defence-worker.js';
test('Discord commits full overfill before refreshing displays and rejects closed requests',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'travian-discord-overfill-')),oldDir=process.env.DEFENCE_DATA_DIR,oldFetch=globalThis.fetch;
 process.env.DEFENCE_DATA_DIR=dir;globalThis.fetch=async()=>{throw Error('fixture refresh unavailable');};
 try{
  await saveState('data/defence/requests.json',[{id:78,status:'active',required_def:1000,collected_def:900,attack_time:'2030-01-02 22:00:00',contributions:[{def_points:900}]}],[]);
  // Simulated display outage after persistence must not change the saved amount.
  assert.equal((await saveDiscordPledge({LOCAL_SYNC:async()=>{}},{player_name:'fixture'},'55',78,'en',250)).amount,250);
  const saved=(await readState('data/defence/requests.json')).data[0];assert.equal(saved.collected_def,1150);assert.equal(saved.contributions[1].def_points,250);assert.equal(saved.status,'closed');
  assert.ok((await saveDiscordPledge({}, {},'55',78,'en',250)).error);
 }finally{globalThis.fetch=oldFetch;if(oldDir===undefined)delete process.env.DEFENCE_DATA_DIR;else process.env.DEFENCE_DATA_DIR=oldDir;await rm(dir,{recursive:true,force:true});}
});

test('amount submission without configured villages records defence immediately',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'travian-direct-'));const oldDir=process.env.DEFENCE_DATA_DIR,oldFetch=globalThis.fetch;process.env.DEFENCE_DATA_DIR=dir;
 const background=[];
 globalThis.fetch=async()=>new Response('{}',{status:200,headers:{'content-type':'application/json'}});
 try{
  await saveState('data/defence/discord_players.json',{'55':{travian_uid:10,player_name:'fixture',villages:[]}},(await readState('data/defence/discord_players.json')).sha);
  await saveState('data/defence/requests.json',[{id:77,status:'active',required_def:1000,collected_def:0,target_x:1,target_y:2,attack_time:'2030-01-02 22:00:00'}],(await readState('data/defence/requests.json')).sha);
  const response=await handleDiscordInteraction({type:5,guild_id:'1430982178074005507',channel_id:'1430982180401578153',member:{user:{id:'55'}},token:'fixture',application_id:'fixture',data:{custom_id:'def_sendamount_77_en',components:[{components:[{value:'250'}]}]}},{DISCORD_BOT_TOKEN:'fixture',DEFENCE_REMINDERS:{send:async()=>{}}},{waitUntil(p){background.push(p);}});
  await Promise.all(background);
  assert.equal(response.status,200);
  const q=(await readState('data/defence/requests.json')).data[0];assert.equal(q.collected_def,250);assert.equal(q.contributions.length,1);assert.deepEqual(q.contributions[0].plan,[]);
 }finally{globalThis.fetch=oldFetch;if(oldDir===undefined)delete process.env.DEFENCE_DATA_DIR;else process.env.DEFENCE_DATA_DIR=oldDir;await rm(dir,{recursive:true,force:true});}
});


test('delegated pledge sync keeps owner attribution, operator and distinct deputies',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'travian-delegated-')),oldDir=process.env.DEFENCE_DATA_DIR,oldFetch=globalThis.fetch;process.env.DEFENCE_DATA_DIR=dir;
 globalThis.fetch=async()=>{throw Error('fixture display unavailable');};const background=[];
 const env={TELEGRAM_BOT_TOKEN:'fixture',DEFENCE_REMINDERS:{send:async()=>{}}},ctx={waitUntil(p){background.push(Promise.resolve(p).catch(()=>{}));}};
 try{
  const c={telegram_id:99,recorded_by_telegram_id:55,recorded_by_name:'Deputy',reminder_telegram_id:55,first_name:'Owner',def_points:250,created_at:'2030-01-01 10:00:00',plan:[]};
  const q={id:77,status:'active',required_def:2000,collected_def:250,attack_time:'2030-01-02 22:00:00',contributions:[c]};
  await saveState('data/defence/requests.json',[q],(await readState('data/defence/requests.json')).sha);
  const incoming={...q,contributions:[c,{...c,recorded_by_telegram_id:56,reminder_telegram_id:56}]};
  const submit=()=>worker.fetch(new Request('http://127.0.0.1/discord/request-sync',{method:'POST',headers:{Authorization:'Bearer fixture','Content-Type':'application/json'},body:JSON.stringify({request:incoming})}),env,ctx);
  await submit();await submit();const saved=(await readState('data/defence/requests.json')).data[0];assert.equal(saved.collected_def,500);assert.equal(saved.contributions.length,2);assert.deepEqual(saved.contributions.map(c=>c.telegram_id),[99,99]);assert.deepEqual(saved.contributions.map(c=>c.recorded_by_telegram_id),[55,56]);assert.deepEqual(saved.contributions.map(c=>c.reminder_telegram_id),[55,56]);
 }finally{await Promise.allSettled(background);globalThis.fetch=oldFetch;if(oldDir===undefined)delete process.env.DEFENCE_DATA_DIR;else process.env.DEFENCE_DATA_DIR=oldDir;await rm(dir,{recursive:true,force:true});}
});
