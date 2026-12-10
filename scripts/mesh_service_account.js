// Run INSIDE the meshcentral container (bootstrap_remote_access.sh copies it in and removes it).
// Enrols TOTP for a service account and creates a non-expiring-by-default login token.
// Secrets go to stdout only (the caller redirects into a root-only file).
// env: MU (user), MP (password), MURL (control.ashx ws url), EXPIRE (minutes, 0 = never)
const WebSocket = require('/opt/meshcentral/meshcentral/node_modules/ws');
const crypto = require('crypto');
const U = process.env.MU, P = process.env.MP, URL = process.env.MURL || 'ws://127.0.0.1:4430/mesh/control.ashx';
const EXPIRE = parseInt(process.env.EXPIRE || '0', 10);
const b64 = s => Buffer.from(s).toString('base64');
function b32dec(s) { const a = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'; let bits = '', out = []; for (const c of s.replace(/=+$/, '').toUpperCase()) { const v = a.indexOf(c); if (v < 0) continue; bits += v.toString(2).padStart(5, '0'); } for (let i = 0; i + 8 <= bits.length; i += 8) out.push(parseInt(bits.substr(i, 8), 2)); return Buffer.from(out); }
function totp(secret) { const c = Buffer.alloc(8); c.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30000))); const h = crypto.createHmac('sha1', b32dec(secret)).update(c).digest(); const o = h[h.length - 1] & 15; return String(((h.readUInt32BE(o) & 0x7fffffff) % 1000000)).padStart(6, '0'); }
function session(auth, onOpen, onMsg) { return new Promise((res, rej) => { const ws = new WebSocket(URL, { headers: { 'x-meshauth': auth } }); const t = setTimeout(() => { ws.close(); rej(new Error('timeout')); }, 20000); ws.on('open', () => onOpen(ws)); ws.on('message', d => { let m; try { m = JSON.parse(d); } catch (e) { return; } if (m.action === 'close') { clearTimeout(t); rej(new Error('closed: ' + (m.msg || m.cause))); } const r = onMsg(ws, m); if (r) { clearTimeout(t); ws.close(); res(r); } }); ws.on('error', e => { clearTimeout(t); rej(e); }); }); }
(async () => {
  let secret = null;
  const r1 = await session(b64(U) + ',' + b64(P), ws => ws.send(JSON.stringify({ action: 'otpauth-request' })), (ws, m) => {
    if (m.action === 'otpauth-request' && m.secret) { secret = m.secret; ws.send(JSON.stringify({ action: 'otpauth-setup', secret, token: totp(secret) })); }
    if (m.action === 'otpauth-setup') return { ok: m.success };
  });
  if (!r1.ok) throw new Error('otp setup failed');
  await new Promise(r => setTimeout(r, 31000));
  const r2 = await session(b64(U) + ',' + b64(P) + ',' + b64(totp(secret)), ws => ws.send(JSON.stringify({ action: 'createLoginToken', name: 'portal-api', expire: EXPIRE })), (ws, m) => {
    if (m.action === 'createLoginToken') return m;
  });
  if (!r2.tokenUser) throw new Error('token not created: ' + (r2.result || 'unknown'));
  console.log(JSON.stringify({ otpsecret: secret, tokenUser: r2.tokenUser, tokenPass: r2.tokenPass }));
})().catch(e => { console.error('ERR ' + e.message); process.exit(1); });
