import type { CanonicalQuote, QuotePersistence } from "./types";
const DB="tradesight-v1-live-quotes", STORE="quotes";
export class IndexedDbQuotePersistence implements QuotePersistence {
  private opening:Promise<IDBDatabase>|null=null;
  private open():Promise<IDBDatabase>{
    if(typeof indexedDB==="undefined") return Promise.reject(new Error("IndexedDB unavailable."));
    if(this.opening) return this.opening;
    const pending=new Promise<IDBDatabase>((resolve,reject)=>{
      const req=indexedDB.open(DB,1);
      req.onupgradeneeded=()=>{if(!req.result.objectStoreNames.contains(STORE))req.result.createObjectStore(STORE,{keyPath:"instrumentId"});};
      req.onsuccess=()=>{const db=req.result;db.onversionchange=()=>{db.close();if(this.opening===pending)this.opening=null;};resolve(db);};
      req.onerror=()=>reject(req.error??new Error("Could not open quote storage."));
      req.onblocked=()=>reject(new Error("Quote storage upgrade blocked by another tab."));
    });
    this.opening=pending;
    void pending.catch(()=>{if(this.opening===pending)this.opening=null;});
    return pending;
  }
  async loadAll():Promise<readonly CanonicalQuote[]>{
    const db=await this.open();
    return new Promise((resolve,reject)=>{
      const tx=db.transaction(STORE,"readonly"),req=tx.objectStore(STORE).getAll();
      req.onsuccess=()=>resolve(req.result as CanonicalQuote[]);
      req.onerror=()=>reject(req.error??new Error("Could not restore cached quotes."));
      tx.onabort=()=>reject(tx.error??new Error("Quote restore aborted."));
    });
  }
  async save(quote:CanonicalQuote):Promise<void>{
    const db=await this.open();
    return new Promise((resolve,reject)=>{
      const tx=db.transaction(STORE,"readwrite");tx.objectStore(STORE).put({...quote});
      tx.oncomplete=()=>resolve();tx.onerror=()=>reject(tx.error??new Error("Could not persist quote."));
      tx.onabort=()=>reject(tx.error??new Error("Quote persistence aborted."));
    });
  }
}
