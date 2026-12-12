import './runtime_network.js';
import {execFile} from 'node:child_process';
// Candidate runtime. No registration, endpoint changes, or local reminder consumer.
import {Client, Events, GatewayIntentBits, Routes} from 'discord.js';
import {handleDiscordInteraction} from './defence-worker.js';
import {makeGatewayBridge} from './discord_gateway_bridge.js';
import {makeCloudflareQueue} from './local_queue_binding.js';

const EXPECTED_APP = '1555623257724682402';
const env = {DISCORD_BOT_TOKEN: process.env.DISCORD_BOT_TOKEN,
  TELEGRAM_BOT_TOKEN: process.env.DEFENCE_TELEGRAM_TOKEN};
if (process.env.DISCORD_GATEWAY_ENABLE !== 'approved') throw Error('Gateway requires explicit activation');
for (const [name, value] of Object.entries(env)) if (!value) throw Error(`Missing ${name}`);
env.DEFENCE_REMINDERS = makeCloudflareQueue(env);
const client = new Client({intents: [GatewayIntentBits.Guilds]});
const tasks = new Set();
let accepting = false;
let endpointTimer;
let stopping = false;
const standbyOnly = process.env.DISCORD_GATEWAY_MODE === 'standby';
const readyDeadline = setTimeout(() => {
  console.error(); process.exitCode = 1; shutdown();
}, 45000);

// Report error categories only, never SDK request bodies or interaction URLs.
console.error = () => process.stderr.write('Discord operation failed; sensitive details suppressed.\n');
const receive = makeGatewayBridge({handleInteraction: (q,e,c)=>String(q.data?.custom_id||'').startsWith('artbook:')?handleArtifactInteraction(q,c):handleDiscordInteraction(q,e,c), env,
  callback: (id, token, body) => client.rest.post(Routes.interactionCallback(id, token), {body, auth: false})});


// Artefact reservations share the Telegram coordinator's SQLite database.
const ART_GUILD='1430982178074005507', ART_CHANNEL='1462702948013441181';
const ART_TEXT={
 en:{title:'🏺 Artefact bookings',book:'➕ Book coordinates',list:'📋 Bookings',remove:'🗑 Delete my booking',language:'🌐 Language',input:'Coordinates: X Y, one pair per line',example:'25 38\n-12 9',empty:'No bookings yet.',saved:'✅ Coordinates booked.',deleted:'✅ Booking deleted.',conflict:'Already booked. Nothing added:',error:'Unable to complete. Refresh and retry. You can only delete your own bookings.',select:'Select a booking to delete',page:'Page',format:'Enter X Y separated by a space; one pair per line. No map check.'},
 ru:{title:'🏺 Бронь координат артефактов',book:'➕ Забронировать координаты',list:'📋 Все брони',remove:'🗑 Удалить мою бронь',language:'🌐 Язык',input:'Координаты: X Y, пара на строку',example:'25 38\n-12 9',empty:'Броней пока нет.',saved:'✅ Координаты забронированы.',deleted:'✅ Бронь удалена.',conflict:'Уже занято. Ничего не добавлено:',error:'Не удалось выполнить. Обновите список и повторите. Можно удалить только свою бронь.',select:'Выберите бронь для удаления',page:'Страница',format:'Введите X Y через пробел; каждая пара с новой строки. Проверки карты нет.'},
 ja:{title:'🏺 秘宝座標の予約',book:'➕ 座標を予約',list:'📋 予約一覧',remove:'🗑 自分の予約を削除',language:'🌐 言語',input:'座標：X Y、1行に1組',example:'25 38\n-12 9',empty:'予約はまだありません。',saved:'✅ 座標を予約しました。',deleted:'✅ 予約を削除しました。',conflict:'予約済みです。追加されませんでした：',error:'処理できませんでした。一覧を更新して再試行してください。削除できるのは自分の予約のみです。',select:'削除する予約を選択',page:'ページ',format:'X Yをスペース区切りで、1行に1組入力。マップ確認は行いません。'}
};
function artButton(label,id){return {type:2,style:2,label,custom_id:'artbook:'+id};}
function artButtons(lang='en'){const t=ART_TEXT[lang]||ART_TEXT.en;return [
 {type:1,components:[artButton(t.book,'add:'+lang),artButton(t.list,'list:0')]},
 {type:1,components:[artButton(t.remove,'remove:0')]},
 {type:1,components:[{type:3,custom_id:'artbook:language',placeholder:'🌐 Русский / English / 日本語',options:[{label:'Русский',value:'ru'},{label:'English',value:'en'},{label:'日本語',value:'ja'}]}]}
 ];}
function artifactData(payload){return new Promise((resolve,reject)=>{
 const child=execFile('/opt/travian-discord-bot/.venv/bin/python',['/opt/travian-discord-bot/artifact_coord_bot.py','--discord-bookings-json'],{timeout:8000,maxBuffer:1024*1024},(error,out)=>{
  if(error)return reject(Error('Artefact storage unavailable'));
  try{resolve(JSON.parse(out));}catch{reject(Error('Invalid artefact response'));}
 });child.stdin.end(JSON.stringify(payload));
});}
function artPage(data,page=0,deleting=false,user='',admin=false){
 const t=ART_TEXT[data.language]||ART_TEXT.en;
 const rows=(data.rows||[]).filter(r=>!deleting||r.owner==='discord:'+user||admin);
 const pages=Math.max(1,Math.ceil(rows.length/10));page=Math.max(0,Math.min(Number(page)||0,pages-1));
 const subset=rows.slice(page*10,page*10+10);
 const text=[t.title,t.format,`${t.page} ${page+1}/${pages} · ${rows.length}`,'',...subset.map(r=>`${r.x}/${r.y} — ${String(r.name).replace(/[\r\n`*_<>]/g,'')} (${String(r.owner).startsWith('discord:')?'Discord':'Telegram'})`)];
 if(!rows.length)text.push(t.empty);
 const components=artButtons(data.language);
 if(deleting&&subset.length)components.unshift({type:1,components:[{type:3,custom_id:'artbook:delete',placeholder:t.select,options:subset.map(r=>({label:`${r.x}/${r.y} — ${r.name}`.slice(0,100),value:String(r.id)}))}]});
 if(pages>1){const nav=[];if(page)nav.push(artButton('⬅️',`${deleting?'remove':'list'}:${page-1}`));if(page+1<pages)nav.push(artButton('➡️',`${deleting?'remove':'list'}:${page+1}`));components.push({type:1,components:nav});}
 return {content:text.join('\n').slice(0,1950),components,allowed_mentions:{parse:[]}};
}
let artifactPin,artifactSignature='',artifactSyncing=false,artifactTimer;
async function refreshArtifactMenu(){
 if(artifactSyncing||!accepting||stopping)return;artifactSyncing=true;
 try{
  const data=await artifactData({user:EXPECTED_APP,action:'list'});data.language='en';
  const signature=JSON.stringify(data.rows);if(signature===artifactSignature&&artifactPin)return;
  if(!artifactPin){const pins=await client.rest.get(`/channels/${ART_CHANNEL}/pins`);const messages=Array.isArray(pins)?pins:(pins.items||[]).map(x=>x.message);artifactPin=messages.find(m=>m.author?.id===EXPECTED_APP&&m.content?.startsWith('🏺 Artefact bookings'))?.id;}
  if(!artifactPin){const recent=await client.rest.get(`/channels/${ART_CHANNEL}/messages?limit=100`);artifactPin=recent.find(m=>m.author?.id===EXPECTED_APP&&m.content?.startsWith('🏺 Artefact bookings'))?.id;}
  const body=artPage(data);
  if(artifactPin)await client.rest.patch(`/channels/${ART_CHANNEL}/messages/${artifactPin}`,{body});
  else{const m=await client.rest.post(`/channels/${ART_CHANNEL}/messages`,{body});artifactPin=m.id;}
  try{await client.rest.put(`/channels/${ART_CHANNEL}/pins/${artifactPin}`);}catch(error){if(Number(error.status)!==403&&Number(error.code)!==50013)throw error;}
  artifactSignature=signature;
 }finally{artifactSyncing=false;}
}
function handleArtifactInteraction(q,context){
 if(q.guild_id!==ART_GUILD||q.channel_id!==ART_CHANNEL)return Response.json({type:4,data:{content:'This artefact menu is only available in its configured channel.',flags:64}});
 const user=q.member?.user||q.user, id=String(user?.id||'');
 const action=q.data?.custom_id?.split(':')[1];
 const admin=(BigInt(q.member?.permissions||'0')&40n)!==0n;
 if(action==='add'){const lang=q.data.custom_id.split(':')[2]||'en',t=ART_TEXT[lang]||ART_TEXT.en;return Response.json({type:9,data:{custom_id:'artbook:submit',title:t.title.slice(0,45),components:[{type:1,components:[{type:4,custom_id:'coordinates',label:t.input.slice(0,45),style:2,required:true,max_length:1500,placeholder:t.example}]}]}});}
 context.waitUntil((async()=>{
  let data;
  try{
   const payload={user:id,username:user?.username,admin,action:'list'};
   if(action==='submit'){payload.action='reserve';payload.coordinates=q.data.components.flatMap(x=>x.components||[]).find(x=>x.custom_id==='coordinates')?.value||'';}
   if(action==='delete'){payload.action='delete';payload.id=q.data.values?.[0];}
   if(action==='language'){payload.action='language';payload.language=q.data.values?.[0];}
   data=await artifactData(payload);
   if(!data.ok){const prior=await artifactData({user:id,action:'list'});const t=ART_TEXT[prior.language]||ART_TEXT.en;const conflict=(data.conflicts||[]).map(r=>`${r.x}/${r.y} — ${String(r.name).replace(/[\r\n`*_<>]/g,'')}`).join('\n');const body=artPage(prior);body.content=(conflict?t.conflict+'\n'+conflict:t.error)+'\n\n'+body.content;await client.rest.patch(`/webhooks/${EXPECTED_APP}/${q.token}/messages/@original`,{body:{...body,content:body.content.slice(0,1950)},auth:false});return;}
   const body=artPage(data,q.data.custom_id.split(':')[2],action==='remove',id,admin);
   if(action==='submit')body.content=(ART_TEXT[data.language]||ART_TEXT.en).saved+'\n\n'+body.content;
   if(action==='delete')body.content=(ART_TEXT[data.language]||ART_TEXT.en).deleted+'\n\n'+body.content;
   await client.rest.patch(`/webhooks/${EXPECTED_APP}/${q.token}/messages/@original`,{body:{...body,content:body.content.slice(0,1950)},auth:false});
   await refreshArtifactMenu();
  }catch{console.error();try{await client.rest.patch(`/webhooks/${EXPECTED_APP}/${q.token}/messages/@original`,{body:{content:'Unable to complete / 処理できませんでした。 Please retry.',allowed_mentions:{parse:[]}},auth:false});}catch{console.error();}}
 })());
 return Response.json({type:5,data:{flags:64}});
}


async function endpointClear() {
  const response = await fetch('https://discord.com/api/v10/oauth2/applications/@me', {
    headers: {Authorization: `Bot ${env.DISCORD_BOT_TOKEN}`}, signal: AbortSignal.timeout(10000),
  });
  if (!response.ok) throw Error('Application check failed');
  const application = await response.json();
  if (application.id !== EXPECTED_APP) throw Error('Wrong application');
  return !application.interactions_endpoint_url;
}

async function shutdown() {
  if (stopping) return;
  stopping = true;
  accepting = false;
  clearTimeout(readyDeadline);
  clearInterval(endpointTimer);
  clearInterval(artifactTimer);
  await client.destroy();
  await Promise.race([Promise.allSettled([...tasks]), new Promise(resolve => {
    const timer = setTimeout(resolve, 20000); timer.unref();
  })]);
}

client.on(Events.Raw, packet => {
  if (!accepting || packet.t !== 'INTERACTION_CREATE') return;
  const task = receive(packet.d).catch(() => console.error());
  tasks.add(task);
  task.finally(() => tasks.delete(task));
});
client.on(Events.Error, () => console.error());
client.on(Events.ShardError, () => console.error());
client.once(Events.ClientReady, async () => {
  try {
    if (client.user.id !== EXPECTED_APP || !client.guilds.cache.has('1430982178074005507')) throw Error('Unexpected identity');
    accepting = (await endpointClear()) && !standbyOnly;
    clearTimeout(readyDeadline);
    artifactTimer=setInterval(()=>refreshArtifactMenu().catch(()=>console.error()),10000);
    await refreshArtifactMenu().catch(()=>console.error());
    console.log(accepting ? 'Gateway ready; accepting interactions.' : 'Gateway standby; Cloudflare endpoint remains configured.');
    endpointTimer = setInterval(async () => {
      try {
        const next = (await endpointClear()) && !standbyOnly && !stopping;
        if (next !== accepting) console.log(next ? 'Gateway accepting interactions.' : 'Gateway paused; endpoint is configured.');
        accepting = next;
      }
      catch { accepting = false; console.error(); }
    }, 10000);
  } catch { process.exitCode = 1; await shutdown(); }
});
for (const signal of ['SIGTERM', 'SIGINT']) process.on(signal, shutdown);
try {
  await endpointClear(); // Validate identity before opening Gateway.
  await client.login(env.DISCORD_BOT_TOKEN);
} catch { console.error(); process.exitCode = 1; await shutdown(); }

