const BASE = 'http://127.0.0.1:8765';
export function liveLabState(companion, attempt, now = Date.now()) {
  const lab = companion.lab;
  if (!lab?.installed) return 'unknown';
  if (!lab.active) return 'missing';
  if (lab.attempt !== attempt) return 'changed';
  return lab.expiresAt * 1000 <= now ? 'expired' : 'active';
}

export function validVMReceipt(data, attempt, mission = 'rhel-link') {
  const required = {
    'rhel-link': ['linkUp','addressCorrect','routePresent','peerReachable','protectedUnchanged'],
    route: ['localGateway','specificRoute','remoteReachable','defaultPreserved','protectedUnchanged'],
    arp: ['peerReachable','neighborCorrect','protectedUnchanged'],
    'config-hosts': ['backupPreserved','hostsMapping','localhostPreserved','nameResolved','peerReachable','protectedUnchanged']
  };
  const checks = required[mission];
  if (!checks) return false;
  return !!(attempt && data?.verified === true && data.active === true && data.target === 'nova-academy' &&
    data.mission === mission && data.attempt === attempt && checks.every(k => data.checks?.[k] === true) &&
    typeof data.receipt === 'string' && /^[a-f0-9]{64}$/.test(data.receipt));
}
export class Companion extends EventTarget {
  constructor(fetcher = globalThis.fetch.bind(globalThis), storage = globalThis.sessionStorage) {
    super(); this.fetcher = fetcher; this.storage = storage; this.info = null; this.vm = null; this.lab = null;
    this.error = ''; this.token = ''; this.attempt = '';
    try { this.token = storage.getItem('nova_lab_token') || ''; } catch {}
  }
  async request(path, method = 'GET', body) {
    const response = await this.fetcher(`${BASE}${path}`, { method, mode: 'cors', cache: 'no-store',
      headers: { ...(this.token && path.startsWith('/lab/') ? { Authorization: `Bearer ${this.token}` } : {}), ...(body ? { 'Content-Type': 'application/json' } : {}) },
      ...(body ? { body: JSON.stringify(body) } : {}), signal: AbortSignal.timeout(method === 'GET' ? 6000 : 24000) });
    const data = await response.json();
    if (!response.ok) { if (response.status === 401) { this.token = ''; try { this.storage.removeItem('nova_lab_token'); } catch {} }
      throw Error(data.error || `Companion returned HTTP ${response.status}.`); }
    return data;
  }
  async probe() {
    this.error = '';
    try {
      // Keep the working original endpoint compatible with version 1.
      this.vm = await this.request('/vm/status');
      try { this.info = await this.request('/health'); } catch { this.info = { version: 1 }; }
      this.lab = this.token && this.info.version >= 2 ? await this.request('/lab/status').catch(error => {
        this.error = error.message;
        return null;
      }) : null;
    } catch { this.vm = null; this.info = null; this.lab = null;
      this.error = 'Start companion/start-companion.bat on Windows, then retry. Allow local-network access if your browser asks.'; }
    this.attempt = this.lab?.attempt || '';
    this.dispatchEvent(new Event('change')); return this.vm;
  }
  async pair(code) {
    const data = await this.request('/pair', 'POST', { code: code.trim().toLowerCase() });
    if (!data.token || data.target !== 'nova-academy') throw Error('Unexpected pairing response.');
    this.token = data.token; try { this.storage.setItem('nova_lab_token', this.token); } catch {}
    await this.probe();
  }
  async operate(op, mission = 'rhel-link') {
    if (!['deploy', 'verify', 'reset'].includes(op)) throw Error('Unsupported lab operation.');
    if (!['rhel-link','route','arp','config-hosts'].includes(mission)) throw Error('This mission has no installed VM backend.');
    const data = await this.request(`/lab/${op}`, 'POST', { mission });
    if (op === 'deploy') {
      if (!data.deployed || !data.active || data.target !== 'nova-academy' || data.mission !== mission || typeof data.attempt !== 'string') throw Error('The VM did not confirm deployment.');
      this.attempt = data.attempt; this.lab = data;
    }
    if (op === 'reset') { this.attempt = ''; this.lab = null; }
    this.dispatchEvent(new Event('change')); return data;
  }
}
