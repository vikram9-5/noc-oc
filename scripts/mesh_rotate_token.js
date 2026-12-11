// Run INSIDE the meshcentral container (scripts/rotate_mesh_token.sh copies it in and removes it).
// Logs in as the service account with password + TOTP, creates a NEW login token with an expiry,
// then removes every other token of that account. Prints only the new token JSON (caller stores it root-only).
// env: MU, MP, MOTP (base32 TOTP secret), EXPIRE (minutes), MURL
const WebSocket = require('/opt/meshcentral/meshcentral/node_modules/ws');
const crypto = require('crypto');
const U = process.env.MU, P = process.env.MP, S = process.env.MOTP, URL = process.env.MURL || 'ws://127.0.0.1:4430/mesh/control.ashx';
const EXPIRE = parseInt(process.env.EXPIRE || '129600', 10);
const b64 = s => Buffer.from(s).toString('base64');
function b32dec(s) { const a = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'; let bits = '', out = []; for (const c of s.replace(/=+$/, '').toUpperCase()) { const v = a.indexOf(c); if (v < 0) continue; bits += v.toString(2).padStart(5, '0'); } for (let i = 0; i + 8 <= bits.length; i += 8) out.push(parseInt(bits.substr(i, 8), 2)); return Buffer.from(out); }
function totp(secret) { const c = Buffer.alloc(8); c.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30000))); const h = crypto.createHmac('sha1', b32dec(secret)).update(c).digest(); const o = h[h.length - 1] & 15; return String(((h.readUInt32BE(o) & 0x7fffffff) % 1000000)).padStart(6, '0'); }
if (!(EXPIRE > 0)) { console.error('ERR EXPIRE must be > 0'); process.exit(1); }
const name = 'portal-api-' + new Date().toISOString().slice(0, 10);
const ws = new WebSocket(URL, { headers: { 'x-meshauth': b64(U) + ',' + b64(P) + ',' + b64(totp(S)) } });
const t = setTimeout(() => { console.error('ERR timeout'); process.exit(1); }, 30000);
let created = null;
ws.on('open', () => ws.send(JSON.stringify({ action: 'createLoginToken', name, expire: EXPIRE })));
ws.on('message', d => {
  let m; try { m = JSON.parse(d); } catch (e) { return; }
  if (m.action === 'close') { console.error('ERR login refused: ' + (m.msg || m.cause)); process.exit(1); }
  if (m.action === 'createLoginToken') {
    if (!m.tokenUser) { console.error('ERR token not created'); process.exit(1); }
    created = m;
    ws.send(JSON.stringify({ action: 'loginTokens' }));
  } else if (m.action === 'loginTokens' && created) {
    const old = (m.loginTokens || []).map(x => x.tokenUser).filter(x => x && x !== created.tokenUser);
    if (old.length && !created.removed) { created.removed = old.length; ws.send(JSON.stringify({ action: 'loginTokens', remove: old })); return; }
    clearTimeout(t);
    console.log(JSON.stringify({ tokenUser: created.tokenUser, tokenPass: created.tokenPass, name, expire_minutes: EXPIRE, removed_old: created.removed || 0, remaining: (m.loginTokens || []).length }));
    ws.close(); process.exit(0);
  }
});
ws.on('error', e => { console.error('ERR ' + e.message); process.exit(1); });
