/* On-Demand VFS + External CDN streaming helper for FlightGear WASM.
 *
 * Shares the IndexedDB persistent cache ('fgdata-cache-v1') with index.html and
 * fetches optional heavy FGData packs (global apt.dat.gz, extra c172p 3D
 * instruments, extra scenery tiles) on demand via /cdn/<rel> (CORP-safe proxy)
 * or a custom ?cdn_base=https://... bucket (e.g. Cloudflare R2 / S3 / jsDelivr).
 */
(function () {
  'use strict';

  const params = new URLSearchParams(window.location.search);
  const CDN_BASE = (params.get('cdn_base') || '/cdn').replace(/\/+$/, '');
  const DB_NAME = 'fgdata-cache-v1';
  const STORE = 'files';

  const PACKS = {
    'apt-full': {
      label: 'Global Airports DB (apt.dat.gz, ~26.8 MB)',
      files: ['Airports/apt.dat.gz'],
    },
    'c172p-instruments': {
      label: 'c172p Extra Avionics & Gauges (KX165, KAP140, KT76A, RPM, EGT, Compass)',
      files: [
        'Aircraft/c172p/Models/Interior/Panel/Instruments/kx165/kx165-1.xml',
        'Aircraft/c172p/Models/Interior/Panel/Instruments/kx165/kx165-1.ac',
        'Aircraft/c172p/Models/Interior/Panel/Instruments/kx165/kx165-2.xml',
        'Aircraft/c172p/Models/Interior/Panel/Instruments/kx165/kx165-2.ac',
        'Aircraft/c172p/Models/Interior/Panel/Instruments/kx165/kx165.png',
        'Aircraft/c172p/Models/Interior/Panel/Instruments/kt76a/kt76a.xml',
        'Aircraft/c172p/Models/Interior/Panel/Instruments/kt76a/kt76a.ac',
        'Aircraft/c172p/Models/Interior/Panel/Instruments/kt76a/kt76a.png',
        'Aircraft/c172p/Models/Interior/Panel/Instruments/kap140/kap140.xml',
        'Aircraft/c172p/Models/Interior/Panel/Instruments/kap140/kap140.ac',
        'Aircraft/c172p/Models/Interior/Panel/Instruments/kap140/kap140.png',
        'Aircraft/c172p/Models/Interior/Panel/Instruments/mag-compass/mag-compass.xml',
        'Aircraft/c172p/Models/Interior/Panel/Instruments/mag-compass/mag-compass.ac',
        'Aircraft/c172p/Models/Interior/Panel/Instruments/RPM/RPM.xml',
        'Aircraft/c172p/Models/Interior/Panel/Instruments/RPM/RPM.ac',
        'Aircraft/c172p/Models/Interior/Panel/Instruments/RPM/RPM.png',
      ],
    },
    'bay-area-scenery': {
      label: 'Bay Area Adjacent Scenery Objects (.stg)',
      files: [
        'Scenery/Objects/w130n30/w123n37/942042.stg',
        'Scenery/Objects/w130n30/w123n37/942043.stg',
        'Scenery/Objects/w130n30/w123n37/942051.stg',
        'Scenery/Objects/w130n30/w123n37/942058.stg',
        'Scenery/Objects/w130n30/w123n37/942059.stg',
      ],
    },
  };

  function openDb() {
    return new Promise((resolve) => {
      if (!window.indexedDB) return resolve(null);
      try {
        const req = indexedDB.open(DB_NAME, 1);
        req.onupgradeneeded = () => {
          if (!req.result.objectStoreNames.contains(STORE)) {
            req.result.createObjectStore(STORE);
          }
        };
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => resolve(null);
      } catch (_) {
        resolve(null);
      }
    });
  }

  function idbGet(db, key) {
    return new Promise((resolve) => {
      if (!db) return resolve(null);
      try {
        const tx = db.transaction(STORE, 'readonly');
        const req = tx.objectStore(STORE).get(key);
        req.onsuccess = () => resolve(req.result || null);
        req.onerror = () => resolve(null);
      } catch (_) {
        resolve(null);
      }
    });
  }

  function idbPut(db, key, val) {
    return new Promise((resolve) => {
      if (!db) return resolve(false);
      try {
        const tx = db.transaction(STORE, 'readwrite');
        tx.objectStore(STORE).put(val, key);
        tx.oncomplete = () => resolve(true);
        tx.onerror = () => resolve(false);
      } catch (_) {
        resolve(false);
      }
    });
  }

  function resolveCdnUrl(cleanRel) {
    if (params.get('cdn_base')) {
      return `${CDN_BASE}/${cleanRel}`;
    }
    if (cleanRel.startsWith('Aircraft/c172p/')) {
      return `${CDN_BASE}/c172p/${cleanRel.slice('Aircraft/c172p/'.length)}`;
    }
    if (cleanRel.startsWith('Scenery/Objects/')) {
      return `${CDN_BASE}/scenery/${cleanRel.slice('Scenery/'.length)}`;
    }
    if (cleanRel.startsWith('Models/')) {
      return `${CDN_BASE}/scenery/${cleanRel}`;
    }
    return `${CDN_BASE}/fgdata/${cleanRel}`;
  }

  async function fetchAndMount(rel, opts = {}) {
    const cleanRel = String(rel || '').replace(/^\/+/, '');
    const key = `/fgdata/${cleanRel}`;
    const db = opts.db || (await openDb());
    let source = 'network';
    let buf = opts.force ? null : await idbGet(db, key);
    if (buf) {
      source = 'idb-cache';
    } else {
      const url = resolveCdnUrl(cleanRel);
      const resp = await fetch(url);
      if (!resp.ok) {
        throw new Error(`CDN HTTP ${resp.status} for ${url}`);
      }
      buf = await resp.arrayBuffer();
      await idbPut(db, key, buf);
    }

    const bytes = new Uint8Array(buf);
    const fs = window.Module && window.Module.FS;
    if (fs) {
      const parent = key.replace(/\/[^/]+$/, '');
      try { fs.mkdirTree(parent); } catch (_) {}
      fs.writeFile(key, bytes);
    }
    return { path: key, bytes: bytes.byteLength, source, mounted: !!fs };
  }

  async function prefetchPack(name, onProgress) {
    const pack = PACKS[name];
    if (!pack) throw new Error(`Unknown pack: ${name}`);
    const db = await openDb();
    const results = [];
    for (let i = 0; i < pack.files.length; i++) {
      const rel = pack.files[i];
      try {
        const res = await fetchAndMount(rel, { db });
        results.push({ ok: true, ...res });
      } catch (err) {
        results.push({ ok: false, path: `/fgdata/${rel}`, error: String(err) });
      }
      if (onProgress) onProgress(i + 1, pack.files.length, results[results.length - 1]);
    }
    return results;
  }

  async function getStats() {
    const db = await openDb();
    if (!db) return { idbAvailable: false, cachedCount: 0, cdnBase: CDN_BASE };
    const count = await new Promise((resolve) => {
      try {
        const tx = db.transaction(STORE, 'readonly');
        const req = tx.objectStore(STORE).count();
        req.onsuccess = () => resolve(req.result || 0);
        req.onerror = () => resolve(0);
      } catch (_) {
        resolve(0);
      }
    });
    return { idbAvailable: true, cachedCount: count, cdnBase: CDN_BASE, packs: Object.keys(PACKS) };
  }

  async function clearCache() {
    const db = await openDb();
    if (!db) return false;
    return new Promise((resolve) => {
      try {
        const tx = db.transaction(STORE, 'readwrite');
        tx.objectStore(STORE).clear();
        tx.oncomplete = () => resolve(true);
        tx.onerror = () => resolve(false);
      } catch (_) {
        resolve(false);
      }
    });
  }

  function ensurePanel() {
    let el = document.getElementById('fg-cdn-panel');
    if (el) return el;
    el = document.createElement('div');
    el.id = 'fg-cdn-panel';
    el.style.cssText = [
      'position:fixed', 'top:54px', 'right:16px', 'width:360px', 'max-width:92vw',
      'background:#161b22', 'border:1px solid #30363d', 'border-radius:8px',
      'padding:14px', 'color:#e6edf3', 'font-size:12px', 'z-index:9999',
      'box-shadow:0 12px 32px rgba(0,0,0,0.55)', 'display:none',
      'font-family:ui-monospace,SFMono-Regular,Menlo,monospace',
    ].join(';');
    el.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
        <strong>On-Demand CDN / VFS</strong>
        <button id="fg-cdn-close" style="background:#21262d;color:#e6edf3;border:1px solid #30363d;border-radius:4px;cursor:pointer;padding:2px 8px;">✕</button>
      </div>
      <div id="fg-cdn-stats" style="color:#8b949e;margin-bottom:10px;">Loading cache stats…</div>
      <div id="fg-cdn-buttons" style="display:flex;flex-direction:column;gap:6px;"></div>
      <div id="fg-cdn-log" style="margin-top:10px;max-height:110px;overflow:auto;background:#0d1117;border:1px solid #30363d;border-radius:4px;padding:6px;font-size:11px;color:#8b949e;"></div>
    `;
    document.body.appendChild(el);
    el.querySelector('#fg-cdn-close').addEventListener('click', () => { el.style.display = 'none'; });

    const btnWrap = el.querySelector('#fg-cdn-buttons');
    const logEl = el.querySelector('#fg-cdn-log');
    const log = (msg) => {
      const line = document.createElement('div');
      line.textContent = msg;
      logEl.appendChild(line);
      logEl.scrollTop = logEl.scrollHeight;
    };

    for (const [id, info] of Object.entries(PACKS)) {
      const btn = document.createElement('button');
      btn.textContent = `Stream: ${info.label}`;
      btn.style.cssText = 'text-align:left;background:#21262d;color:#e6edf3;border:1px solid #30363d;border-radius:4px;padding:6px 8px;cursor:pointer;font-size:11px;';
      btn.addEventListener('click', async () => {
        btn.disabled = true;
        log(`Streaming ${id}…`);
        const res = await prefetchPack(id, (done, total, last) => {
          log(`  [${done}/${total}] ${last.ok ? 'OK' : 'ERR'} ${last.path} (${last.source || last.error})`);
        });
        const ok = res.filter((r) => r.ok).length;
        log(`Done ${id}: ${ok}/${res.length} mounted.`);
        btn.disabled = false;
        refreshStats();
      });
      btnWrap.appendChild(btn);
    }

    const clr = document.createElement('button');
    clr.textContent = 'Clear IndexedDB Cache';
    clr.style.cssText = 'background:#3d1f23;color:#f85149;border:1px solid #6e2b33;border-radius:4px;padding:6px 8px;cursor:pointer;font-size:11px;margin-top:4px;';
    clr.addEventListener('click', async () => {
      await clearCache();
      log('IndexedDB cache cleared.');
      refreshStats();
    });
    btnWrap.appendChild(clr);

    async function refreshStats() {
      const s = await getStats();
      el.querySelector('#fg-cdn-stats').textContent = `CDN: ${s.cdnBase} | IDB cached: ${s.cachedCount} files`;
    }
    el._refreshStats = refreshStats;
    return el;
  }

  function openPanel() {
    const el = ensurePanel();
    el.style.display = el.style.display === 'none' ? 'block' : 'none';
    if (el.style.display === 'block' && el._refreshStats) el._refreshStats();
  }

  window.addEventListener('keydown', (e) => {
    if (e.ctrlKey && e.shiftKey && e.key.toLowerCase() === 'c') {
      e.preventDefault();
      openPanel();
    }
  });

  window.__fgOnDemandVFS = {
    cdnBase: CDN_BASE,
    PACKS,
    fetchAndMount,
    prefetchPack,
    getStats,
    clearCache,
    openPanel,
  };
})();
