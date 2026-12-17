// A viewport observation is evidence of exposure only. Never block a cook on telemetry.
function stockAction(kind, ids, surface) {
    ids = ids.filter(Boolean);
    if (!ids.length) return;
    fetch('/history/interaction', {method:'POST', keepalive:true,
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({kind, ids, surface})}).catch(()=>{});
}
const seenStock = new Set(), pendingStock = new Map();
let stockTimer;
function flushStock() {
    for (const [surface, ids] of pendingStock) {
        while (ids.length) stockAction('visible', ids.splice(0, 150), surface);
    }
    pendingStock.clear();
}
window.addEventListener('pagehide', flushStock);
const stockObserver = window.IntersectionObserver && new IntersectionObserver(entries=>{
    for (const entry of entries) {
        const {history:id, surface} = entry.target.dataset;
        if (!entry.isIntersecting || entry.intersectionRatio <= 0 || !entry.target.isConnected || document.hidden || seenStock.has(id)) continue;
        seenStock.add(id);
        if (!pendingStock.has(surface)) pendingStock.set(surface, []);
        pendingStock.get(surface).push(id);
        clearTimeout(stockTimer);
        stockTimer = setTimeout(flushStock, 150);
    }
}, {threshold:0.01});
function resetStockObserver() { stockObserver?.disconnect(); }
document.addEventListener('visibilitychange', ()=>{
    if (document.hidden) flushStock();
    else document.querySelectorAll('[data-surface]').forEach(node=>{
        stockObserver?.unobserve(node);
        stockObserver?.observe(node);
    });
});
function observeStock(node, id, surface, check, target) {
    if (!id) return;
    target = target || (check && node.querySelector('p')) || node;
    target.dataset.history=id;
    target.dataset.surface=surface;
    stockObserver?.observe(target);
    if (!check) return;
    const panel=document.createElement('details'), title=document.createElement('summary');
    title.textContent='Record actual stock';
    panel.append(title);
    node.append(panel);
    panel.ontoggle=async()=>{
        if (!panel.open || panel.dataset.loaded) return;
        panel.dataset.loaded='1';
        stockAction('check_opened',[id],surface);
        const url='/history/check/'+id;
        try {
            const response=await fetch(url);
            if (!response.ok) throw Error();
            const {batches}=await response.json();
            for (const b of batches) {
                const form=document.createElement('form'), label=document.createElement('label');
                const input=document.createElement('input'), save=document.createElement('button');
                const status=document.createElement('p');
                label.textContent=(b.name?b.name+' · ':'')+'Batch '+b.id+' · '+(b.storage_location||'')+' · Total remaining ('+b.quantity_unit+')';
                input.type='number'; input.step='any'; input.min='0'; input.required=true;
                label.append(input);
                save.textContent='Save count';
                form.append(label,save,status);
                panel.append(form);
                form.onsubmit=async e=>{
                    e.preventDefault();
                    if (form.dataset.saved || save.disabled) return;
                    save.disabled=true;
                    try {
                        const result=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},
                            body:JSON.stringify({batch_id:b.id,quantity:Number(input.value)})});
                        const data=await result.json();
                        if (!result.ok) throw Error(data.error);
                        form.dataset.saved='1';
                        input.disabled=true;
                        form.replaceChildren(status);
                        status.textContent=surface==='cook'
                            ? 'Stock saved. Reload before cooking. Reloading resets unsaved edits.'
                            : 'Stock saved. Regenerate the list to update recommendations.';
                    } catch (err) {
                        status.textContent=err.message||'Check stock before retrying.';
                        save.disabled=false;
                    }
                };
            }
        } catch { panel.append('Unable to load batches. Refresh to retry.'); }
    };
}
document.querySelectorAll('[data-history]').forEach(node=>observeStock(node,
    node.dataset.history,node.dataset.market?'supermarket':'shopping',node.dataset.check));
