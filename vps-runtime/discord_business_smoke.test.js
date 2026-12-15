import {mkdtemp,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import test from 'node:test';
import assert from 'node:assert/strict';
import {handleDiscordInteraction} from './defence-worker.js';

test('existing handler preserves registration, modal permissions and validation without external writes', async () => {
  const original = globalThis.fetch;
  const dir=await mkdtemp(join(tmpdir(),'travian-smoke-'));
  process.env.DEFENCE_DATA_DIR=dir;
  globalThis.fetch=async()=>{throw Error('Unexpected external dependency');};
  const base = {id: 'test', token: 'test-token', application_id: '1555623257724682402',
    guild_id: '1430982178074005507', channel_id: '1430982180401578153',
    member: {user: {id: 'test-user'}, permissions: '8192'}};
  const ctx = {waitUntil() {throw Error('Unexpected background mutation');}};
  const run = async patch => (await handleDiscordInteraction({...base, ...patch}, {}, ctx)).json();
  try {
    const def = await run({type: 2, data: {name: 'def'}});
    assert.equal(def.type, 4);
    assert.ok(def.data.components.length);
    for (const language of ['en', 'ja']) {
      const modal = await run({type: 3, data: {custom_id: `def_register_${language}`}});
      assert.equal(modal.type, 9);
      assert.equal(modal.data.custom_id, `def_coords_${language}`);
    }
    const create = await run({type: 3, data: {custom_id: 'def_create_en'}});
    assert.equal(create.type, 9);
    const denied = await run({type: 3, data: {custom_id: 'def_create_en'}, member: {...base.member, permissions: '0'}});
    assert.equal(denied.type, 4);
    assert.match(denied.data.content, /permission/i);
    const invalid = await run({type: 5, data: {custom_id: 'def_createval_en', components: []}});
    assert.equal(invalid.type, 4);
    assert.match(invalid.data.content, /Check coordinates/);

  } finally { globalThis.fetch = original; await rm(dir,{recursive:true,force:true}); }
});

test('WORLD, Sokol and Fun can register, add own villages and pledge defence; other alliances and duplicates are rejected', async () => {
  const {readFile,writeFile}=await import('node:fs/promises');
  const dir=await mkdtemp(join(tmpdir(),'travian-allied-registration-'));
  const previousDir=process.env.DEFENCE_DATA_DIR,originalFetch=globalThis.fetch;
  process.env.DEFENCE_DATA_DIR=dir;
  const backgrounds=[],patches=[];
  const row=(x,uid,aid)=>`(${100+x},${x},1,1,${200+x},'Village ${x}',${uid},'Player ${uid}',${aid},'Alliance ${aid}',1000);`;
  const map=[row(10,210,2),row(11,210,2),row(20,220,8),row(21,220,8),row(30,230,11),row(31,230,11),row(40,240,3)].join('\n');
  globalThis.fetch=async(url,options={})=>{
    url=String(url);
    if(url.endsWith('/map.sql'))return new Response(map);
    if(url.includes('/webhooks/')){patches.push(JSON.parse(options.body||'{}'));return Response.json({});}
    if(url.startsWith('https://discord.com/api/v10/')){
      if(url.includes('/threads/active')||url.includes('/threads/archived/'))return Response.json({threads:[]});
      if((options.method||'GET')==='GET')return Response.json([]);
      return Response.json({id:'stub-message-or-thread'});
    }
    throw Error('Unexpected network request: '+url);
  };
  const env={LOCAL_SYNC:async()=>{},DISCORD_BOT_TOKEN:'fake-test-token',STRICT_DEFENCE_SYNC:true,DEFENCE_REMINDERS:{send:async()=>{}}};
  const ctx={waitUntil(promise){backgrounds.push(promise);}};
  const base={id:'test',token:'fake',application_id:'1555623257724682402',guild_id:'1430982178074005507',channel_id:'1430982180401578153',member:{user:{id:'user'},permissions:'8192'}};
  const run=async(user,custom,value,type=5)=>(await handleDiscordInteraction({...base,type,member:{...base.member,user:{id:user,username:user}},data:{custom_id:custom,components:[{components:[{value}]}]}},env,ctx)).json();
  const players=async()=>JSON.parse(await readFile(join(dir,'discord_players.json'),'utf8'));
  try {
    await writeFile(join(dir,'players.json'),'{}');
    await writeFile(join(dir,'requests.json'),JSON.stringify([{id:1,status:'active',target_x:10,target_y:1,target_player:'Ally',required_def:1000,collected_def:0,attack_time:'2099-01-01 13:00:00'}]));
    for(const [x,uid,aid] of [[10,210,2],[20,220,8],[30,230,11]]) {
      const user='user'+aid;
      const registered=await run(user,'def_coords_en',`${x} 1`);
      assert.match(registered.data.content,/Registration complete/);
      assert.equal((await players())[user].travian_uid,uid);
      const added=await run(user,'def_addcoords_en',`${x+1} 1`);
      assert.match(added.data.content,/Saved/);
      assert.equal((await players())[user].villages.length,2);
      const sent=await run(user,'def_sendamount_1_en','100');
      assert.equal(sent.type,5);
      await Promise.all(backgrounds.splice(0));
      assert.match(patches.at(-1).content,/Defence added/);
      const requests=JSON.parse(await readFile(join(dir,'requests.json'),'utf8'));
      assert.equal(requests[0].contributions.at(-1).user_id,user);
      assert.equal(requests[0].contributions.at(-1).def_points,100);
    }
    assert.equal(JSON.parse(await readFile(join(dir,'requests.json'),'utf8'))[0].collected_def,300);
    const rejected=await run('enemy','def_coords_en','40 1');
    assert.match(rejected.data.content,/WORLD.*Сокол.*Fun Е/);assert.equal((await players()).enemy,undefined);
    const duplicate=await run('duplicate','def_coords_ja','20 1');assert.match(duplicate.data.content,/既に/);
    const wrongOwner=await run('user8','def_addcoords_en','10 1');assert.match(wrongOwner.data.content,/another Travian account/);
    for(const [x,allowed] of [[20,true],[30,true],[40,false]]){
      const response=await handleDiscordInteraction({...base,type:5,data:{custom_id:'def_createval_en',components:[['coords',`${x} 1`],['attack','2099-01-02 13:00:00'],['required','1000']].map(([custom_id,value])=>({components:[{custom_id,value}]}))}},env,ctx);
      assert.equal((await response.json()).type,5);await Promise.all(backgrounds.splice(0));
      const requests=JSON.parse(await readFile(join(dir,'requests.json'),'utf8'));
      assert.equal(requests.some(q=>q.target_x===x),allowed);
      assert.match(patches.at(-1).content,allowed?/Defence request created/:/Target must belong/);
    }
    await writeFile(join(dir,'players.json'),JSON.stringify({'telegram-user':{travian_uid:220}}));
    const crossPlatform=await run('duplicate2','def_coords_en','20 1');assert.match(crossPlatform.data.content,/already registered/);
  } finally {
    await Promise.allSettled(backgrounds);globalThis.fetch=originalFetch;
    if(previousDir===undefined)delete process.env.DEFENCE_DATA_DIR;else process.env.DEFENCE_DATA_DIR=previousDir;
    await rm(dir,{recursive:true,force:true});
  }
});

test('deferred defence replies finish before auxiliary outages, retry HTTP errors and deduplicate interaction replays',async()=>{
 const {readFile,writeFile}=await import('node:fs/promises');
 const dir=await mkdtemp(join(tmpdir(),'travian-deferred-defence-')),oldDir=process.env.DEFENCE_DATA_DIR,oldFetch=globalThis.fetch,oldPython=process.env.DEFENCE_PYTHON;
 process.env.DEFENCE_DATA_DIR=dir;
 const events=[],replies=[],background=[];let throttle=false,patchAttempts=0;
 const env={DISCORD_BOT_TOKEN:'fixture',LOCAL_SYNC:async()=>{events.push('sync');throw Error('fixture sync outage');},DEFENCE_REMINDERS:{send:async()=>{events.push('reminder');throw Error('fixture queue outage');}}};
 globalThis.fetch=async(url,options={})=>{
  if(String(url).includes('/webhooks/')){
   patchAttempts++;
   if(throttle){throttle=false;return Response.json({retry_after:0.01},{status:429});}
   events.push('reply');replies.push(JSON.parse(options.body));return Response.json({});
  }
  assert.ok(events.includes('reply'),'public updates must happen after the private acknowledgement');
  throw Error('fixture display outage');
 };
 const ctx={waitUntil(p){background.push(p);}};
 const interaction=(id,custom,value)=>({id,token:'fixture-token',application_id:'1555623257724682402',guild_id:'1430982178074005507',channel_id:'1430982180401578153',member:{user:{id:'55'},permissions:'0'},type:custom.startsWith('def_src')?3:5,data:{custom_id:custom,components:[{components:[{value}]}]}});
 const run=async(id,custom,value)=>{
  const response=await handleDiscordInteraction(interaction(id,custom,value),env,ctx);
  assert.equal((await response.json()).type,5);await Promise.all(background.splice(0));
 };
 try{
  await writeFile(join(dir,'players.json'),'{}');
  await writeFile(join(dir,'discord_players.json'),JSON.stringify({'55':{travian_uid:1,player_name:'fixture',race:'roman',language:'en',villages:[]}}));
  await writeFile(join(dir,'requests.json'),JSON.stringify([{id:134,status:'active',required_def:50000,collected_def:0,target_x:10,target_y:10,attack_time:'2099-01-01 13:00:00',contributions:[]}]));
  await run('amount-one','def_sendamount_134_en','3000');
  assert.match(replies.at(-1).content,/Defence added/);
  assert.ok(events.indexOf('reply')<events.indexOf('sync'));
  await run('amount-one','def_sendamount_134_en','3000');
  let saved=JSON.parse(await readFile(join(dir,'requests.json'),'utf8'))[0];
  assert.equal(saved.collected_def,3000);assert.equal(saved.contributions.length,1);
  assert.ok(saved.contributions[0].submission_key.includes('amount-one'));
  throttle=true;const before=patchAttempts;
  await run('amount-two','def_sendamount_134_en','100');
  assert.equal(patchAttempts-before,2);assert.match(replies.at(-1).content,/Defence added/);
  saved=JSON.parse(await readFile(join(dir,'requests.json'),'utf8'))[0];assert.equal(saved.collected_def,3100);
  await writeFile(join(dir,'discord_players.json'),JSON.stringify({'55':{travian_uid:1,player_name:'fixture',race:'roman',language:'en',villages:[{coordinates:'1 1',arena:0,troops:{legionnaire:100},hero:{present:false}}]}}));
  await run('amount-route','def_sendamount_134_en','200');
  assert.ok(replies.at(-1).components.length);assert.match(replies.at(-1).content,/Departure option/);
  await run('route-one','def_src_134_0_0_en_a200','');
  assert.match(replies.at(-1).content,/Defence added/);assert.match(replies.at(-1).content,/Send by/);
  saved=JSON.parse(await readFile(join(dir,'requests.json'),'utf8'))[0];assert.equal(saved.collected_def,3300);
  assert.ok(saved.contributions.at(-1).plan.length);assert.ok(events.includes('reminder'));
  process.env.DEFENCE_PYTHON='/nonexistent-fixture-python';
  await run('storage-failure','def_sendamount_134_en','100');
  assert.match(replies.at(-1).content,/Could not finish/);
 }finally{
  await Promise.allSettled(background);globalThis.fetch=oldFetch;
  if(oldDir===undefined)delete process.env.DEFENCE_DATA_DIR;else process.env.DEFENCE_DATA_DIR=oldDir;
  if(oldPython===undefined)delete process.env.DEFENCE_PYTHON;else process.env.DEFENCE_PYTHON=oldPython;
  await rm(dir,{recursive:true,force:true});
 }
});
