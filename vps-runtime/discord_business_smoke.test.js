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
