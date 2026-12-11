export function parseSample(line) {
  let p;
  try { p = typeof line === 'string' ? JSON.parse(line) : line; } catch { return null; }
  if (!p || p.type !== 'sample' || p.v !== 1 || p.temp_source !== 'imu_die') return null;
  if (typeof p.boot !== 'string' || !/^[a-zA-Z0-9-]{1,64}$/.test(p.boot) || typeof p.device !== 'string' || p.device.length > 64) return null;
  if (!['seq', 'ms'].every(k => Number.isInteger(p[k]) && p[k] >= 0 && p[k] <= 0xffffffff)) return null;
  if (!['x','y','z','gx','gy','gz','temp'].every(k => typeof p[k] === 'number' && Number.isFinite(p[k]))) return null;
  if (['x','y','z'].some(k => Math.abs(p[k]) > 8.01) || ['gx','gy','gz'].some(k => Math.abs(p[k]) > 2001) || p.temp < -40 || p.temp > 125) return null;
  return Object.fromEntries(['v','device','boot','seq','ms','x','y','z','gx','gy','gz','temp','temp_source'].map(k=>[k,p[k]]));
}
export const delta32 = (a,b) => (a-b) >>> 0;
export function csvCell(value) {
  let s = String(value ?? '');
  // Neutralize spreadsheet formulas in user-entered names/notes.
  if (/^[\s]*[=+@-]/.test(s) && typeof value !== 'number') s = "'" + s;
  return '"' + s.replaceAll('"','""') + '"';
}
export function csv(rows) { return '\ufeff' + rows.map(row=>row.map(csvCell).join(',')).join('\r\n') + '\r\n'; }
export function demoSample(ms, variant=0) {
  const t=ms/1000, motion=Math.sin(t/8+variant)*.26;
  return {type:'sample', v:1, device:'demo', boot:'demo', seq:Math.floor(ms/50), ms,
    x:motion+Math.sin(t*2.7)*.018, y:Math.cos(t/6+variant)*.16, z:.94+Math.sin(t/4)*.04,
    gx:Math.sin(t)*4, gy:Math.cos(t)*3, gz:Math.sin(t/2)*2,
    temp:32+variant*.8+(1-Math.exp(-t/65))*2.4+Math.sin(t/9)*.07, temp_source:'imu_die'};
}
