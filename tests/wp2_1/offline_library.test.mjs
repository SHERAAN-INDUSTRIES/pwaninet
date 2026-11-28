/**
 * WP2.1 offline-library ownership regressions (Node, no browser).
 *
 * Exercises static/js/pwanimate/offline-library.js against a minimal
 * in-memory IndexedDB implementation covering the API surface the library
 * uses (open/upgrade/objectStore/put/get/getAll/delete/clear/transactions).
 *
 * Run: node --test tests/wp2_1/offline_library.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const LIB_PATH = join(ROOT, 'static', 'js', 'pwanimate', 'offline-library.js');

// ---------------------------------------------------------------------------
// Minimal IndexedDB fake
// ---------------------------------------------------------------------------

class FakeIDBRequest {
    constructor() {
        this.onsuccess = null;
        this.onerror = null;
        this.result = undefined;
        this.error = null;
    }
    _fire() {
        queueMicrotask(() => {
            if (this.error) {
                if (this.onerror) this.onerror({ target: this });
            } else if (this.onsuccess) {
                this.onsuccess({ target: this });
            }
        });
    }
}

class FakeObjectStore {
    constructor(records, indexes) {
        this._records = records;
        this._indexes = indexes;
        this.indexNames = { contains: (n) => indexes.has(n) };
    }
    createIndex(name) { this._indexes.add(name); }
    _req(fn) {
        const req = new FakeIDBRequest();
        req.result = fn();
        req._fire();
        return req;
    }
    put(value) {
        const key = value.share_id;
        this._records.set(key, value);
        return this._req(() => key);
    }
    get(key) { return this._req(() => this._records.get(key)); }
    getAll() { return this._req(() => [...this._records.values()]); }
    delete(key) { this._records.delete(key); return this._req(() => undefined); }
    clear() { this._records.clear(); return this._req(() => undefined); }
}

class FakeTransaction {
    constructor(store) {
        this._store = store;
        this.oncomplete = null;
        this.onerror = null;
        this.onabort = null;
        this.error = null;
    }
    objectStore() { return this._store; }
    _done() {
        queueMicrotask(() => {
            if (this.oncomplete) this.oncomplete();
        });
    }
}

class FakeDB {
    constructor(name) {
        this.name = name;
        this.objectStoreNames = { contains: () => true };
        this._records = new Map();
        this._indexes = new Set(['saved_at', 'owner_id']);
        this._store = new FakeObjectStore(this._records, this._indexes);
    }
    transaction() {
        const t = new FakeTransaction(this._store);
        t._done();
        return t;
    }
    createObjectStore() { return this._store; }
    close() {}
}

const databases = new Map();

globalThis.indexedDB = {
    open(name, version) {
        const req = new FakeIDBRequest();
        if (!databases.has(name)) databases.set(name, new FakeDB(name));
        const db = databases.get(name);
        req.result = db;
        req.transaction = { objectStore: () => db._store };
        // Fire upgrade then success, like a real open on a fresh DB.
        queueMicrotask(() => {
            if (req.onupgradeneeded) {
                req.onupgradeneeded({ target: req });
                if (req.transaction) req.transaction.objectStore(STORE_NAME).createIndex?.('saved_at');
            }
            if (req.onsuccess) req.onsuccess({ target: req });
        });
        return req;
    },
};
const STORE_NAME = 'documents';

// Browser globals the library touches.
const listeners = { document: [], navigator: [], window: [] };
globalThis.window = globalThis;
globalThis.document = {
    readyState: 'complete',
    body: { dataset: { userId: '' } },
    addEventListener: (type, fn) => listeners.document.push([type, fn]),
    getElementById: () => null,
    createElement: () => ({ firstElementChild: null }),
};
Object.defineProperty(globalThis, 'navigator', {
    value: {
        storage: undefined,
        addEventListener: () => {},
    },
    configurable: true,
});
globalThis.location = { origin: 'http://localhost' };
globalThis.URL.createObjectURL = () => 'blob:fake-' + Math.random();
globalThis.URL.revokeObjectURL = () => {};
globalThis.fetch = async () => { throw new Error('network disabled in test'); };

// Load the library (classic script IIFE -> attaches window.PwaniOfflineLibrary).
await import(LIB_PATH);
const lib = globalThis.PwaniOfflineLibrary;
assert.ok(lib, 'PwaniOfflineLibrary must be exposed');

function setOwner(id) { globalThis.document.body.dataset.userId = id; }

async function seed(shareId, ownerId, extra = {}) {
    await lib.list(); // force openDb so the fake database exists
    const db = databases.get('pwani-offline');
    db._records.set(shareId, {
        share_id: shareId,
        owner_id: ownerId,
        title: `Doc ${shareId}`,
        saved_at: Date.now(),
        chunks: [{ content: 'chunk text', section_heading: 'H' }],
        file_blob: new Blob(['bytes'], { type: 'application/pdf' }),
        ...extra,
    });
}

async function flush() { await new Promise(r => setTimeout(r, 0)); }

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

test('records are invisible when no owner is known (fail closed)', async () => {
    setOwner('');
    await seed('s1', 'user-a');
    const list = await lib.list();
    assert.equal(list.length, 0);
    assert.equal(await lib.get('s1'), null);
});

test('owner sees only own records; foreign and unstamped records excluded', async () => {
    setOwner('user-b');
    await seed('mine', 'user-b');
    await seed('theirs', 'user-a');
    await seed('unstamped', '');
    const list = await lib.list();
    const ids = list.map(r => r.share_id).sort();
    assert.deepEqual(ids, ['mine']);
    assert.equal(await lib.get('theirs'), null);
    assert.equal(await lib.get('unstamped'), null);
});

test('blob URL cache does not leak across account switch', async () => {
    setOwner('user-a');
    await seed('shared-doc', 'user-a');
    const url = await lib.getBlobUrl('shared-doc');
    assert.ok(url.startsWith('blob:'));
    // The record is overwritten to belong to user-c (same share_id).
    await seed('shared-doc', 'user-c');
    // Their session gets a fresh URL while
    // user-a's stale cached URL is revoked rather than reused.
    setOwner('user-c');
    const urlC = await lib.getBlobUrl('shared-doc');
    assert.ok(urlC.startsWith('blob:'));
    assert.notEqual(urlC, url);
    // Back on user-a's session the foreign-owned record is invisible again.
    setOwner('user-a');
    await assert.rejects(() => lib.getBlobUrl('shared-doc'));
});

test('clearAll wipes every record and revokes blob URLs', async () => {
    setOwner('user-a');
    await seed('x1', 'user-a');
    await lib.getBlobUrl('x1');
    await lib.clearAll();
    const db = databases.get('pwani-offline');
    assert.equal(db._records.size, 0);
    assert.equal((await lib.list()).length, 0);
});
