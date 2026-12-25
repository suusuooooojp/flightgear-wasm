/* On-demand VFS loader for FlightGear WASM with tiered preload,
 * IndexedDB persistent caching, and external CDN fallback.
 *
 * Resolution order for /fgdata/<rel>:
 *   1. Emscripten MEMFS (already mounted)
 *   2. IndexedDB persistent cache (fgdata-cache-v1)
 *   3. Local origin /fgdata/<rel> (for bundled subset & WebGL2 overrides)
 *   4. External CDN:
 *      - Aircraft/c172p/* -> direct CORS jsDelivr CDN (Access-Control-Allow-Origin: *, CORP: cross-origin)
 *      - Scenery/*, Models/* -> /cdn/scenery/<rel> (COEP-safe streaming proxy on serve.py)
 *      - other fgdata paths  -> /cdn/fgdata/<rel>  (COEP-safe streaming proxy on serve.py)
 */
(function () {
  'use strict';

  const DB_NAME = 'fgdata-cache-v1';
  const STORE_NAME = 'files';
  const JSDELIVR_C172 = 'https://cdn.jsdelivr.net/gh/c172p-team/c172p@master/';

  function openCache() {
    return new Promise((resolve) => {
      if (!window.indexedDB) return resolve(null);
      try {
        const req = indexedDB.open(DB_NAME, 1);
        req.onupgradeneeded = () => {
          if (!req.result.objectStoreNames.contains(STORE_NAME)) {
            req.result.createObjectStore(STORE_NAME);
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
        const tx = db.transaction(STORE_NAME, 'readonly');
        const req = tx.objectStore(STORE_NAME).get(key);
        req.onsuccess = () => resolve(req.result || null);
        req.onerror = () => resolve(null);
      } catch (_) {
        resolve(null);
      }
    });
  }

  function idbPut(db, key, val) {
    if (!db) return;
    try {
      const tx = db.transaction(STORE_NAME, 'readwrite');
      tx.objectStore(STORE_NAME).put(val, key);
    } catch (_) {}
  }

  function externalCdnUrl(rel) {
    if (rel.startsWith('Aircraft/c172p/')) {
      return JSDELIVR_C172 + rel.slice('Aircraft/c172p/'.length);
    }
    if (rel.startsWith('Scenery/') || rel.startsWith('Models/')) {
      return '/cdn/scenery/' + rel;
    }
    return '/cdn/fgdata/' + rel;
  }

  function isLazyAsset(rel, activeAircraft) {
    // Keep non-active heavy aircraft assets out of the blocking boot tier
    if (activeAircraft !== 'c172p' && rel.startsWith('Aircraft/c172p/')) return true;
    if (rel.startsWith('Sounds/')) return true;
    if (rel.startsWith('Geodata/')) return true;
    if (rel.startsWith('Scenery/Objects/')) return true;
    if (rel.startsWith('Models/')) return true;
    if (rel.startsWith('Aircraft/c172p/Models/Interior/Panel/Instruments/') && activeAircraft !== 'c172p') return true;
    return false;
  }

  const NAVCACHE_PATH = '/home/web_user/.fgfs/navdata_2024_2.cache';
  const NAVCACHE_GZ_REL = 'navdata_2024_2.cache.gz';
  // Exact stat_cache mtimes (seconds) from the prebuilt worldwide navdata_2024_2.cache
  // so NavDataCache::isRebuildRequired() matches delta==0 without forcing fghome-readonly.
  const NAVCACHE_STAMPS = {
    '/fgdata/Airports/apt.dat.gz': 1798185852,
    '/fgdata/Airports/metar.dat.gz': 1798187388,
    '/fgdata/Navaids/fix.dat.gz': 1798185854,
    '/fgdata/Navaids/nav.dat.gz': 1798185853,
    '/fgdata/Navaids/carrier_nav.dat.gz': 1798185853,
    '/fgdata/Navaids/awy.dat.gz': 1798185854,
  };

  class FlightGearVfs {
    constructor() {
      this.db = null;
      this.FS = null;
      this.log = () => {};
      this.inflight = new Map();
      this.stats = {
        coreTotal: 0,
        coreLoaded: 0,
        lazyTotal: 0,
        lazyLoaded: 0,
        cached: 0,
        localLoaded: 0,
        cdnLoaded: 0,
        failed: 0,
        bytesLoaded: 0,
      };
      this._coreList = [];
      this._lazyList = [];
    }

    async init(FS, logFn) {
      this.FS = FS;
      this.log = logFn || (() => {});
      this.db = await openCache();
    }

    _applyNavStamp(vfsPath) {
      const stamp = NAVCACHE_STAMPS[vfsPath];
      if (!stamp || !this.FS || typeof this.FS.utime !== 'function') return;
      try {
        if (this.FS.analyzePath(vfsPath).exists) {
          this.FS.utime(vfsPath, stamp * 1000, stamp * 1000);
        }
      } catch (_) {}
    }

    _writeVfs(rel, buf) {
      const key = `/fgdata/${rel}`;
      const data = new Uint8Array(buf);
      const parent = key.replace(/\/[^/]+$/, '');
      try { this.FS.mkdirTree(parent); } catch (_) {}
      this.FS.writeFile(key, data);
      this._applyNavStamp(key);
      this.stats.bytesLoaded += data.byteLength;
      return data.byteLength;
    }

    async mountPrebuiltNavCache() {
      if (!this.FS) return { ok: false, error: 'VFS not initialized' };
      try {
        this.FS.mkdirTree('/home/web_user/.fgfs');
      } catch (_) {}
      try {
        if (this.FS.analyzePath(NAVCACHE_PATH).exists && this.FS.stat(NAVCACHE_PATH).size > 1024 * 1024) {
          Object.keys(NAVCACHE_STAMPS).forEach((p) => this._applyNavStamp(p));
          return { ok: true, source: 'memfs', bytes: this.FS.stat(NAVCACHE_PATH).size };
        }
      } catch (_) {}

      // 1. IndexedDB persistent cache
      try {
        const hit = await idbGet(this.db, NAVCACHE_PATH);
        if (hit && hit.byteLength > 1024 * 1024) {
          const data = new Uint8Array(hit);
          this.FS.writeFile(NAVCACHE_PATH, data);
          Object.keys(NAVCACHE_STAMPS).forEach((p) => this._applyNavStamp(p));
          this.stats.cached++;
          this.stats.bytesLoaded += data.byteLength;
          this.log('vfs', `mounted prebuilt ${NAVCACHE_PATH} (${data.byteLength} bytes, idb)`);
          return { ok: true, source: 'idb', bytes: data.byteLength };
        }
      } catch (_) {}

      // 2. Fetch gzipped cache from local /fgdata/ or /cdn/fgdata/
      const urls = [`/fgdata/${NAVCACHE_GZ_REL}`, `/cdn/fgdata/${NAVCACHE_GZ_REL}`];
      for (const url of urls) {
        try {
          const resp = await fetch(url);
          if (!resp.ok) continue;
          let buf;
          if (typeof DecompressionStream === 'function' && resp.body) {
            const ds = new DecompressionStream('gzip');
            buf = await new Response(resp.body.pipeThrough(ds)).arrayBuffer();
          } else {
            buf = await resp.arrayBuffer();
          }
          if (!buf || buf.byteLength < 1024 * 1024) continue;
          const data = new Uint8Array(buf);
          idbPut(this.db, NAVCACHE_PATH, buf);
          this.FS.writeFile(NAVCACHE_PATH, data);
          Object.keys(NAVCACHE_STAMPS).forEach((p) => this._applyNavStamp(p));
          const source = url.startsWith('/cdn/') ? 'cdn' : 'local';
          if (source === 'cdn') this.stats.cdnLoaded++; else this.stats.localLoaded++;
          this.stats.bytesLoaded += data.byteLength;
          this.log('vfs', `mounted prebuilt ${NAVCACHE_PATH} (${data.byteLength} bytes, ${source})`);
          return { ok: true, source, bytes: data.byteLength };
        } catch (err) {
          this.log('stderr', `prebuilt navcache fetch warning (${url}): ${err.message}`);
        }
      }
      return { ok: false, error: 'not found' };
    }

    async fetchFile(rel, opts = {}) {
      const clean = String(rel || '').replace(/^\/+/, '').replace(/^fgdata\//, '');
      if (!clean || clean.includes('..')) throw new Error(`Invalid VFS path: ${rel}`);
      if (!this.FS) throw new Error('VFS not initialized yet');

      const vfsPath = `/fgdata/${clean}`;
      try {
        if (!opts.force && this.FS.analyzePath(vfsPath).exists) {
          return { path: vfsPath, source: 'memfs', cached: true };
        }
      } catch (_) {}

      if (this.inflight.has(clean)) return this.inflight.get(clean);

      const job = (async () => {
        // 1. IndexedDB persistent cache
        if (!opts.force) {
          const hit = await idbGet(this.db, vfsPath);
          if (hit) {
            const bytes = this._writeVfs(clean, hit);
            this.stats.cached++;
            return { path: vfsPath, source: 'idb', bytes };
          }
        }

        // 2. Local origin /fgdata/<rel>
        if (!opts.cdnOnly) {
          try {
            const resp = await fetch(vfsPath);
            if (resp.ok) {
              const buf = await resp.arrayBuffer();
              idbPut(this.db, vfsPath, buf);
              const bytes = this._writeVfs(clean, buf);
              this.stats.localLoaded++;
              return { path: vfsPath, source: 'local', bytes };
            }
          } catch (_) {}
        }

        // 3. External CDN fallback
        const cdnUrl = externalCdnUrl(clean);
        const resp = await fetch(cdnUrl, { mode: 'cors' });
        if (!resp.ok) {
          throw new Error(`HTTP ${resp.status} for ${clean} (CDN: ${cdnUrl})`);
        }
        const buf = await resp.arrayBuffer();
        idbPut(this.db, vfsPath, buf);
        const bytes = this._writeVfs(clean, buf);
        this.stats.cdnLoaded++;
        return { path: vfsPath, source: 'cdn', url: cdnUrl, bytes };
      })();

      this.inflight.set(clean, job);
      try {
        return await job;
      } finally {
        this.inflight.delete(clean);
      }
    }

    async _runPool(list, concurrency, onEach) {
      let idx = 0;
      const worker = async () => {
        while (true) {
          const i = idx++;
          if (i >= list.length) return;
          const rel = list[i];
          try {
            const res = await this.fetchFile(rel);
            onEach(rel, res, null);
          } catch (err) {
            this.stats.failed++;
            onEach(rel, null, err);
          }
        }
      };
      await Promise.all(Array.from({ length: Math.min(concurrency, list.length) }, worker));
    }

    async preloadTiered(files, opts = {}) {
      const activeAircraft = opts.activeAircraft || 'ufo';
      const onProgress = opts.onProgress || (() => {});
      const onLazyDone = opts.onLazyDone || (() => {});
      const concurrency = opts.concurrency || 16;

      this._coreList = [];
      this._lazyList = [];
      for (const rel of files) {
        if (isLazyAsset(rel, activeAircraft)) {
          this._lazyList.push(rel);
        } else {
          this._coreList.push(rel);
        }
      }
      this.stats.coreTotal = this._coreList.length;
      this.stats.lazyTotal = this._lazyList.length;

      // Tier 0: blocking boot essentials only
      await this._runPool(this._coreList, concurrency, (rel, res, err) => {
        if (!err) {
          this.stats.coreLoaded++;
          this.log('vfs', `mounted /fgdata/${rel} (${res.bytes} bytes, ${res.source})`);
        } else {
          this.log('stderr', `core VFS error: ${err.message}`);
        }
        onProgress(this.getStats());
      });

      // Tier 1: non-blocking background streaming via external CDN / local / IndexedDB
      this._lazyPromise = (async () => {
        await new Promise((r) => setTimeout(r, 800));
        await this._runPool(this._lazyList, 8, (rel, res, err) => {
          if (!err) {
            this.stats.lazyLoaded++;
          }
        });
        this.log('vfs', `lazy VFS stream complete (${this.stats.lazyLoaded}/${this.stats.lazyTotal}, cached=${this.stats.cached}, cdn=${this.stats.cdnLoaded})`);
        onLazyDone(this.getStats());
      })();

      return this.getStats();
    }

    async prefetchPrefix(prefix, allFiles = []) {
      const matches = allFiles.filter((f) => f.startsWith(prefix));
      const results = [];
      await this._runPool(matches, 8, (rel, res, err) => {
        results.push({ rel, ok: !err, source: res ? res.source : null, error: err ? err.message : null });
      });
      return results;
    }

    getStats() {
      return Object.assign({}, this.stats);
    }
  }

  window.FlightGearVfs = FlightGearVfs;
  window.__fgVfs = new FlightGearVfs();
})();
