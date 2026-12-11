import express from 'express';
import {SerialPort} from 'serialport';
import net from 'node:net';
import {mkdirSync} from 'node:fs';
import {fileURLToPath} from 'node:url';
import path from 'node:path';
import {Store} from './store.mjs';
import {parseSample,delta32,csv,demoSample} from './protocol.mjs';

const root=path.dirname(fileURLToPath(import.meta.url));
const dataDir=process.env.DATA_DIR || path.join(root,'data');
mkdirSync(dataDir,{recursive:true});
let store; // Open/recover only after exclusively binding the port.
const app=express(), port=Number(process.env.PORT || 8787);
let serial=null, wifiSocket=null, wifiHost='', connecting=false, buffer='', active=null, latest=null, previous=null;
let source='serial', connectedPath='', error='', lastReceived=0, invalid=0, live=[], pending=[], demoTimer=null;
const clients=new Set();
const emit=(event,data)=>{
  const message=`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
  // res.write() returning false only means the buffer is full (backpressure), not a
  // broken connection; ending the response here was disconnecting clients on every burst.
  for(const res of clients) {try {res.write(message);} catch {clients.delete(res);}}
};
function state() {
  const fresh=Date.now()-lastReceived < 2000;
  return {source,connected:source==='demo'||Boolean(serial?.isOpen)||Boolean(wifiSocket),fresh,path:connectedPath,error,invalid,
    active:active ? store.get(active.id) : null, latest:fresh?latest:null, sessions:store.list(),server_time:Date.now()};
}
function endSession(status='completed',reason=null) {
  if(!active) return;
  store.finish(active.id,status,reason); active=null;
  emit('state',state());
}
function receive(p) {
  const now=Date.now();
  if(previous && p.boot===previous.boot && p.device===previous.device) {
    const delta=delta32(p.seq,previous.seq);
    if(delta===0 || delta>0x7fffffff) return; // duplicate or out-of-order frame
    if(active && delta>1) store.drop(active.id,delta-1);
  }
  if(active && (p.boot!==active.boot || p.device!==active.device)) endSession('interrupted','裝置重新啟動或更換');
  previous=p; latest={...p,received_at:now}; lastReceived=now; error='';
  const sample={...latest,t_ms:active?delta32(p.ms,active.start_ms):p.ms};
  if(active) {
    // A long dropout is a discontinuity, never silently join across it.
    if(active.lastReceived && now-active.lastReceived>2000) endSession('interrupted','資料中斷超過 2 秒');
    else {store.add(active.id,p,sample.t_ms,now);active.lastReceived=now;sample.session_id=active.id;}
  }
  live.push(sample); if(live.length>600) live.shift(); pending.push(sample);
}
function line(text) {
  const p=parseSample(text);
  if(p) return receive(p);
  try {const m=JSON.parse(text); if(m.type==='stop' && m.v===1) endSession(); else if(m.type==='error') error='裝置回報 IMU 讀取失敗'; else if(m.type==='sample') invalid++;} catch {/* Ignore ROM/boot logs. */}
}
function consume(chunk) {
  buffer+=chunk.toString();
  let idx;
  while((idx=buffer.indexOf('\n'))>=0) {
    const row=buffer.slice(0,idx).trim(); buffer=buffer.slice(idx+1);
    if(row.length<=2048) line(row); else invalid++;
  }
  if(buffer.length>8192) {buffer='';invalid++;}
}
function connectWifi(host) {
  if(connecting || wifiSocket || source!=='wifi') return;
  if(!host || !/^[a-zA-Z0-9.:-]+$/.test(host)) {error='請輸入 M5Stick 的 IP 位址';return;}
  connecting=true; wifiHost=host;
  const socket=net.createConnection({host,port:8765});
  wifiSocket=socket; connectedPath=`${host}:8765`;
  socket.setNoDelay(true);
  socket.setTimeout(3000);
  socket.on('data',chunk=>{if(source==='wifi' && wifiSocket===socket) consume(chunk);});
  socket.on('timeout',()=>socket.destroy(new Error('WiFi 資料逾時')));
  socket.on('error',e=>{connecting=false;if(wifiSocket===socket) error=`WiFi 連線錯誤：${e.message}`;});
  socket.on('close',()=>{connecting=false;if(wifiSocket!==socket)return;wifiSocket=null;connectedPath='';previous=null;lastReceived=0;endSession('interrupted','WiFi 已斷線');emit('state',state());});
  socket.on('connect',()=>{connecting=false;buffer='';error='';previous=null;lastReceived=0;live=[];emit('state',state());});
}
async function connectSerial(requested) {
  if(connecting || serial?.isOpen || source!=='serial') return;
  connecting=true;
  try {
    const ports=await SerialPort.list();
    const candidates=ports.filter(p=>/usbserial|usbmodem/i.test(p.path) || ['10c4','1a86','0403'].includes(p.vendorId?.toLowerCase()));
    if(!requested && candidates.length>1) {error='偵測到多個 USB 裝置，請在裝置設定選擇連接埠';return;}
    const target=requested ? ports.find(p=>p.path===requested) : candidates[0];
    if(!target) {error='尚未找到 M5StickC Plus，請檢查 USB 線';return;}
    const s=new SerialPort({path:target.path,baudRate:115200,autoOpen:false});
    serial=s;
    s.on('error',e=>{error=`USB 連線錯誤：${e.message}`;});
    s.on('close',()=>{if(serial===s){serial=null;connectedPath='';previous=null;lastReceived=0;endSession('interrupted','USB 已斷線');emit('state',state());}});
    s.on('data',chunk=>{
      if(source!=='serial' || serial!==s) return;
      consume(chunk);
    });
    await new Promise((resolve,reject)=>s.open(e=>e?reject(e):resolve()));
    connectedPath=target.path;buffer='';error='';previous=null;lastReceived=0;live=[];
    // Do not deliberately toggle ESP32's reset/boot lines after opening.
    s.set({dtr:false,rts:false},()=>{});
    emit('state',state());
  } catch(e) {error=`無法開啟 USB：${e.message}`;serial=null;} finally {connecting=false;}
}
async function changeSource(next,requested) {
  if(active) throw Object.assign(new Error('請先完成目前回合再切換資料來源'),{status:409});
  if(!['serial','wifi','demo'].includes(next)) throw Object.assign(new Error('不支援的資料來源'),{status:400});
  if(connecting) throw Object.assign(new Error('裝置連線中，請稍候'),{status:409});
  source=next;
  if(demoTimer) {clearInterval(demoTimer);demoTimer=null;}
  if(serial) {const old=serial;serial=null;if(old.isOpen) await new Promise(resolve=>old.close(()=>resolve()));}
  if(wifiSocket) {const old=wifiSocket;wifiSocket=null;old.destroy();}
  connectedPath='';previous=null;latest=null;lastReceived=0;live=[];pending=[];buffer='';error='';
  if(next==='demo') {
    const start=Date.now();let nextSampleMs=0;
    // Emulate a device buffer: host timer jitter must not invent missing sequence numbers.
    demoTimer=setInterval(()=>{const elapsed=Date.now()-start;while(nextSampleMs<=elapsed){receive(parseSample(demoSample(nextSampleMs)));nextSampleMs+=50;}},50);
  } else if(next==='wifi') connectWifi(requested);
  else await connectSerial(requested);
  emit('state',state());
}
app.use((req,res,next)=>{
  const host=req.headers.host?.split(':')[0];
  if(!['localhost','127.0.0.1'].includes(host)) return res.status(403).json({error:'僅允許 localhost 存取'});
  const origin=req.headers.origin;
  if(origin && ![`http://localhost:${port}`,`http://127.0.0.1:${port}`].includes(origin)) return res.status(403).json({error:'不允許跨來源操作'});
  res.set('X-Content-Type-Options','nosniff');
  res.set('Cache-Control','no-store');
  next();
});
app.use('/api/assistant/chat',express.json({limit:'9mb'}));
app.use(express.json({limit:'16kb'}));
app.get('/api/state',(req,res)=>res.json({...state(),live}));
app.get('/api/ports',async(req,res)=>res.json(await SerialPort.list()));
app.get('/api/events',(req,res)=>{
  res.set({'Content-Type':'text/event-stream','Cache-Control':'no-cache','Connection':'keep-alive'});res.flushHeaders();
  clients.add(res);res.write(`event: state\ndata: ${JSON.stringify(state())}\n\n`);
  req.on('close',()=>clients.delete(res));
});
app.post('/api/source',async(req,res)=>{await changeSource(req.body.source,req.body.path);res.json(state());});
app.post('/api/sessions',(req,res)=>{
  if(active) return res.status(409).json({error:'上一位使用者的回合尚未完成'});
  const participant=typeof req.body.participant==='string'?req.body.participant.trim():'';
  const notes=typeof req.body.notes==='string'?req.body.notes.trim():'';
  if(!participant || participant.length>80 || notes.length>2000) return res.status(400).json({error:'請填寫使用者名稱（最多 80 字），筆記最多 2000 字'});
  if(!latest || Date.now()-lastReceived>2000) return res.status(409).json({error:'尚未收到有效感測資料，請確認裝置連線'});
  active=store.create({participant,notes,source,boot:latest.boot,device:latest.device,start_ms:latest.ms});
  // Explicitly retain the start sample at t=0; subsequent samples use device time.
  store.add(active.id,latest,0);active.lastReceived=Date.now();
  emit('state',state());res.status(201).json(store.get(active.id));
});
app.post('/api/sessions/:id/stop',(req,res)=>{
  if(active?.id!==req.params.id) return res.status(409).json({error:'此回合目前未在記錄'});
  endSession();res.json(store.get(req.params.id));
});
app.get('/api/sessions/:id',(req,res)=>{
  const session=store.get(req.params.id);if(!session)return res.status(404).json({error:'找不到回合'});
  res.json({session,samples:store.samples(session.id)});
});
app.get('/api/sessions/:id/export',(req,res)=>{
  const s=store.get(req.params.id);if(!s)return res.status(404).json({error:'找不到回合'});
  const samples=store.samples(s.id);
  if(req.query.format==='json') {res.attachment(`brew-${s.id}.json`);return res.json({schema_version:1,units:{t_ms:'ms',x:'g',y:'g',z:'g',gx:'deg/s',gy:'deg/s',gz:'deg/s',temp:'°C'},temperature_source:'imu_die',session:s,samples});}
  const header=['session_id','participant','source','status','notes','started_at','received_at','elapsed_s','device_ms','seq','x_g','y_g','z_g','gyro_x_dps','gyro_y_dps','gyro_z_dps','temperature_c','temperature_source'];
  const rows=samples.map(p=>[s.id,s.participant,s.source,s.status,s.notes,new Date(s.started_at).toISOString(),new Date(p.received_at).toISOString(),p.t_ms/1000,p.device_ms,p.seq,p.x,p.y,p.z,p.gx,p.gy,p.gz,p.temp,'imu_die']);
  res.attachment(`brew-${s.id}.csv`).type('text/csv').send(csv([header,...rows]));
});
app.get('/api/export/summary',(req,res)=>{
  const ids=String(req.query.ids||'').split(',');const rows=store.list().filter(s=>ids.includes(s.id));
  if(!rows.length) return res.status(400).json({error:'請至少選擇一個回合'});
  const keys=['id','participant','source','status','started_at','duration_ms','sample_count','dropped','avg_x','avg_y','avg_z','avg_temp','min_temp','max_temp','notes'];
  res.attachment('brew-comparison.csv').type('text/csv').send(csv([keys,...rows.map(s=>keys.map(k=>s[k]))]));
});
app.post('/api/demo/examples',(req,res)=>{
  if(active)return res.status(409).json({error:'請先完成目前回合'});
  store.db.exec('BEGIN');
  try {
    for(let v=0;v<3;v++) {
      const started_at=Date.now()-(3-v)*300000;
      const s=store.create({participant:`示範使用者 ${String.fromCharCode(65+v)}`,notes:'合成示範資料，非實際沖煮量測。',source:'demo',boot:'demo',device:'demo',start_ms:0,started_at});
      const duration=[150,180,165][v];
      for(let ms=0;ms<=duration*1000;ms+=50) store.add(s.id,demoSample(ms,v),ms,started_at+ms);
      store.finish(s.id);store.db.prepare('UPDATE sessions SET ended_at=? WHERE id=?').run(started_at+duration*1000,s.id);
    }
    store.db.exec('COMMIT');
  } catch(e) {store.db.exec('ROLLBACK');throw e;}
  emit('state',state());res.status(201).json(store.list());
});
app.use((err,req,res,next)=>{console.error(err.message);res.status(err.status||500).json({error:err.status?err.message:'操作失敗，資料已保留，請檢查伺服器紀錄'});});
const server=app.listen(port,'127.0.0.1',err=>{
  if(err){console.error(`無法啟動接收服務：${err.message}`);process.exit(1);}
  try {store=new Store(path.join(dataDir,'brew-lab.sqlite'));}
  catch(e){console.error(`資料庫無法開啟：${e.message}`);process.exit(1);}
  console.log(`M5Stack IMU receiver ready: http://localhost:${port}`);
  if(process.env.AUTO_CONNECT!=='0')connectSerial();
});
const timers=[setInterval(()=>{if(pending.length){emit('samples',pending);pending=[];}},250),setInterval(()=>{
  if(active && Date.now()-lastReceived>2000) endSession('interrupted','資料中斷超過 2 秒');
  if(active && Date.now()-active.started_at>60*60*1000) endSession('completed','已達單次 60 分鐘上限');
  if(serial?.isOpen) serial.write(`REC ${active?1:0}\n`,()=>{});
  if(wifiSocket?.writable) wifiSocket.write(`REC ${active?1:0}\n`);
  emit('state',state());
},1000),setInterval(()=>{
  if(source==='serial' && serial?.isOpen && lastReceived && Date.now()-lastReceived>3000) {
    // A USB port can remain open after the device stream stalls; reopening it
    // lets the existing auto-connect loop recover without requiring a page refresh.
    serial.close(()=>{});
  }
  if(process.env.AUTO_CONNECT!=='0' && source==='serial' && !serial?.isOpen)connectSerial();
  if(process.env.AUTO_CONNECT!=='0' && source==='wifi' && !wifiSocket && wifiHost)connectWifi(wifiHost);
},1000)];
function shutdown(){timers.forEach(clearInterval);clearInterval(demoTimer);endSession('interrupted','伺服器已停止');for(const c of clients)c.end();if(serial?.isOpen)serial.close();server.close(()=>{store.close();process.exit(0);});}
process.on('SIGTERM',shutdown);process.on('SIGINT',shutdown);
