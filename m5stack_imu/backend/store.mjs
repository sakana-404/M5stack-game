import {DatabaseSync} from 'node:sqlite';
import {randomUUID} from 'node:crypto';
export class Store {
  constructor(path) {
    this.summaryCache=null;
    this.db=new DatabaseSync(path);
    this.db.exec(`PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON; PRAGMA synchronous=FULL;
    CREATE TABLE IF NOT EXISTS sessions (
      id TEXT PRIMARY KEY, participant TEXT NOT NULL, notes TEXT NOT NULL, source TEXT NOT NULL,
      started_at INTEGER NOT NULL, ended_at INTEGER, status TEXT NOT NULL, reason TEXT,
      boot TEXT NOT NULL, device TEXT NOT NULL, start_ms INTEGER NOT NULL, dropped INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS samples (
      session_id TEXT NOT NULL REFERENCES sessions(id), seq INTEGER NOT NULL, t_ms INTEGER NOT NULL,
      received_at INTEGER NOT NULL, device_ms INTEGER NOT NULL,
      x REAL NOT NULL, y REAL NOT NULL, z REAL NOT NULL, gx REAL NOT NULL, gy REAL NOT NULL, gz REAL NOT NULL, temp REAL NOT NULL,
      PRIMARY KEY(session_id,seq)
    ); CREATE INDEX IF NOT EXISTS sample_time ON samples(session_id,t_ms);`);
    this.db.prepare(`UPDATE sessions SET status='interrupted',reason='伺服器重新啟動',ended_at=COALESCE((SELECT MAX(received_at) FROM samples WHERE session_id=sessions.id),started_at) WHERE status='recording'`).run();
    this.insert=this.db.prepare('INSERT INTO samples VALUES (?,?,?,?,?,?,?,?,?,?,?,?)');
  }
  create({participant,notes='',source,boot,device,start_ms,started_at=Date.now()}) {
    const id=randomUUID();
    this.db.prepare('INSERT INTO sessions (id,participant,notes,source,started_at,status,boot,device,start_ms) VALUES (?,?,?,?,?,?,?,?,?)').run(id,participant,notes,source,started_at,'recording',boot,device,start_ms);
    this.summaryCache=null;
    return this.get(id);
  }
  add(id,p,t,received=Date.now()) {
    this.insert.run(id,p.seq,t,received,p.ms,p.x,p.y,p.z,p.gx,p.gy,p.gz,p.temp);
    const s=this.summaryCache?.find(s=>s.id===id);
    if(s){const n=s.sample_count;s.duration_ms=Math.max(s.duration_ms,t);for(const k of ['x','y','z','temp']){s['avg_'+k]=((s['avg_'+k]??0)*n+p[k])/(n+1);s['min_'+k]=n?Math.min(s['min_'+k],p[k]):p[k];s['max_'+k]=n?Math.max(s['max_'+k],p[k]):p[k];}s.sample_count=n+1;}
  }
  finish(id,status='completed',reason=null) {const ended_at=Date.now();this.db.prepare('UPDATE sessions SET status=?,reason=?,ended_at=? WHERE id=?').run(status,reason,ended_at,id);const s=this.summaryCache?.find(s=>s.id===id);if(s)Object.assign(s,{status,reason,ended_at});}
  drop(id,n) {this.db.prepare('UPDATE sessions SET dropped=dropped+? WHERE id=?').run(n,id);const s=this.summaryCache?.find(s=>s.id===id);if(s)s.dropped+=n;}
  get(id) {return this.summaryCache?.find(s=>s.id===id)||this.summaryQuery(id)[0];}
  list() {return this.summaryCache??=this.summaryQuery();}
  summaryQuery(id) { return this.db.prepare(`SELECT s.*,COUNT(p.seq) sample_count,COALESCE(MAX(p.t_ms),0) duration_ms,
    AVG(p.temp) avg_temp,MIN(p.temp) min_temp,MAX(p.temp) max_temp,
    AVG(p.x) avg_x,AVG(p.y) avg_y,AVG(p.z) avg_z,
    MIN(p.x) min_x,MAX(p.x) max_x,MIN(p.y) min_y,MAX(p.y) max_y,MIN(p.z) min_z,MAX(p.z) max_z
    FROM sessions s LEFT JOIN samples p ON p.session_id=s.id ${id?'WHERE s.id=?':''} GROUP BY s.id ORDER BY s.started_at DESC`).all(...(id?[id]:[])); }
  samples(id) {return this.db.prepare('SELECT * FROM samples WHERE session_id=? ORDER BY t_ms,seq').all(id);}
  close() {this.db.close();}
}
