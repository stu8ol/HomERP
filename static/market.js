// Keep each pending line until the server acknowledges this exact revision.
(() => {
  const $ = selector => document.querySelector(selector);
  const rows = [...document.querySelectorAll('.shop-row')];
  const prefix = 'homerp.shop.11.';
  const status = $('#status'), sync = $('#sync'), copy = $('#copy');
  const homes = new Map(rows.map(r => [r, r.parentNode === $('#done') ? $('#reopened') : r.parentNode]));
  let busy = false, backup, durable = true;
  const pending = new Map();

  function persist(key, change) {
    if (change) pending.set(key,change);
    else pending.delete(key);
    try {
      if (change) localStorage.setItem(prefix+key,JSON.stringify(change));
      else localStorage.removeItem(prefix+key);
    } catch { durable = false; }
  }
  try {
    localStorage.setItem(prefix+'test','1');
    localStorage.removeItem(prefix+'test');
    for (const k of Object.keys(localStorage)) {
      if (k.startsWith(prefix)) {
        const x = JSON.parse(localStorage.getItem(k));
        if (x && prefix+x.revision===k && typeof x.checked==='boolean') pending.set(x.revision,x);
      }
    }
  } catch { durable = false; }

  function paint(row, value) {
    row.classList.toggle('collected',value);
    row.querySelector('.tick').textContent = value ? '✓' : '';
    row.querySelector('button').setAttribute('aria-label',
      (value?'Uncheck ':'Collect ')+row.querySelector('.item-name').textContent);
    const parent = value ? $('#done') : homes.get(row);
    if (row.parentNode!==parent) parent.append(row);
    parent.hidden = false;
  }
  function label(row) {
    return row.querySelector('.item-name').textContent+' '+(row.querySelector('.amount')?.textContent||'');
  }
  function update(info='') {
    const n = $('#done').children.length;
    $('#count').textContent = (rows.length-n)+' remaining · '+n+' collected';
    $('progress').value = n;
    $('#finish').hidden = !n;
    document.querySelectorAll('main form:not(.shop-row) button').forEach(b=>b.disabled=busy||pending.size>0);
    status.textContent = (durable?'Local saving on':'Tab only · storage unavailable')+
      ' · '+pending.size+' unsynced. '+info;
    sync.hidden = !pending.size;
    sync.disabled = busy;
    $('#conflicts').replaceChildren();
    const lines = rows.map(r=>(r.classList.contains('collected')?'[x] ':'[ ] ')+label(r));
    for (const [rev,x] of pending) {
      if (rows.some(r=>r.dataset.rev===rev)) continue;
      const p = document.createElement('p'), b = document.createElement('button');
      p.textContent = 'Changed or removed · '+x.label+' · phone says '+(x.checked?'collected':'needed');
      lines.push(p.textContent);
      b.textContent = 'Discard this phone edit';
      b.disabled = busy;
      b.onclick = () => {
        if (confirm('Keep the server version and discard this phone edit?')) {
          persist(rev,null); update();
        }
      };
      p.append(b); $('#conflicts').append(p);
    }
    if (backup) URL.revokeObjectURL(backup);
    backup = URL.createObjectURL(new Blob([lines.join('\n')],{type:'text/plain;charset=utf-8'}));
    copy.href = backup;
    copy.hidden = false;
  }
  for (const row of rows) {
    const saved = pending.get(row.dataset.rev);
    if (saved) paint(row,saved.checked);
    row.onsubmit = event => {
      event.preventDefault();
      if (busy) return;
      const revision = row.dataset.rev, checked = !row.classList.contains('collected');
      persist(revision,{id:Number(row.elements.item_id.value),revision,checked,label:label(row)});
      paint(row,checked);
      update();
    };
  }
  sync.onclick = async () => {
    busy = true;
    rows.forEach(r=>r.querySelector('button').disabled=true);
    update('Syncing…');
    const controller = new AbortController();
    const timer = setTimeout(()=>controller.abort(),12000);
    let message;
    try {
      const response = await fetch('/shopping/sync',{method:'POST',signal:controller.signal,
        headers:{'Content-Type':'application/json'},body:JSON.stringify({changes:[...pending.values()]})});
      if (!response.ok) throw Error();
      const {accepted} = await response.json();
      for (const [rev,next] of Object.entries(accepted)) {
        const row = rows.find(r=>r.dataset.rev===rev);
        if (row) row.dataset.rev = next;
        persist(rev,null);
      }
      message = pending.size ? 'List changed. Reload at home to compare phone edits.' : 'Synced. Refresh at home for other changes.';
    } catch { message = 'Sync failed. Reconnect and retry.'; }
    finally {
      clearTimeout(timer);
      busy = false;
      rows.forEach(r=>r.querySelector('button').disabled=false);
      update(message);
    }
  };
  update();
})();
