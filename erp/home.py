"""Household dashboard, optional stock checks and cook receipts."""
from datetime import date, timedelta
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from sqlalchemy import select, text, func
from sqlalchemy.orm import joinedload
from erp.database import SessionLocal
from erp.models import Batch, Transaction, TransactionType, Recipe, Product
from erp.history import Event
from erp.meal_history import recent as recent_cooks
from erp.inventory import change_stock_in_session
from erp.expiry import date_fields, usable_for_normal_allocation
from erp.planner import Entry, SLOTS
from erp.conversions import DISPLAY_UNITS, convert
from erp import shopping, plan_actions

home = Blueprint('home', __name__)


def form_stamp(batch, transaction_id):
    # SQLite can store identical timestamps for successive writes. The ledger
    # advances even when a consumption and its undo restore the same quantity.
    return '|'.join(map(str, (batch.id, transaction_id, batch.updated_at,
                             batch.quantity, batch.quantity_unit, *date_fields(batch),
                             batch.product.preferred_unit, batch.product.unit_mass_g,
                             batch.product.density_g_ml)))


def current_stamp(s, batch):
    # Called under BEGIN IMMEDIATE so another writer cannot slip past this check.
    tid = s.scalar(select(func.max(Transaction.id)).where(Transaction.batch_id == batch.id))
    return form_stamp(batch, tid)


def stock(s):
    # Fetch stock and each batch's latest ledger id in one consistent read.
    ledger = (select(Transaction.batch_id, func.max(Transaction.id).label('tid'))
              .group_by(Transaction.batch_id).subquery())
    query = (select(Batch, ledger.c.tid)
             .outerjoin(ledger, ledger.c.batch_id == Batch.id)
             .options(joinedload(Batch.product))
             .where((Batch.quantity > 0) | Batch.quantity.is_(None)))
    rows = []
    for batch, tid in s.execute(query):
        batch.form_stamp = form_stamp(batch, tid)
        rows.append(batch)
    return rows


def group_dates(batches, today):
    groups = {k: [] for k in ('Past use-by','Use soon','Worth checking','No expiry date')}
    for b in batches:
        use, best, estimate, review = date_fields(b)
        dates = [(d, label) for d,label in zip((use,best,estimate,review),
                 ('Use-by','Best before','Estimated','Review')) if d]
        soon = today + timedelta(days=3)
        if use and use < today:
            key = 'Past use-by'
        elif use and use <= soon:
            key = 'Use soon'
        elif (review and review <= today) or any(d and d < today for d in (best,estimate)):
            key = 'Worth checking'
        elif any(d and d <= soon for d in (best,estimate)):
            key = 'Use soon'
        elif not (use or best or estimate):
            key = 'No expiry date'
        else:
            continue
        groups[key].append((b,dates))
    for rows in groups.values():
        rows.sort(key=lambda r: (min((d for d,_ in r[1]),default=date.max),r[0].product.name))
    return groups


COUNT_UNITS = ('item','items','portion','portions')


def quick_units(b):
    """Keep native count shortcuts and support weighed stock by preference."""
    native = b.quantity_unit
    preferred = b.product.preferred_unit or native
    if preferred.lower() in COUNT_UNITS:
        preferred = preferred.lower().rstrip('s')
    if preferred not in DISPLAY_UNITS:
        preferred = native
    try:
        cost = 1 if preferred == native else convert(1,preferred,native,b.product,b)['quantity']
    except ValueError:
        preferred, cost = native, 1
    b.log_unit = preferred
    b.shortcut_unit = None
    b.shortcut_cost = None
    if preferred.lower() in COUNT_UNITS and 0 < cost <= b.quantity:
        b.shortcut_unit, b.shortcut_cost = preferred, cost
    elif native.lower() in COUNT_UNITS and b.quantity >= 1:
        b.shortcut_unit, b.shortcut_cost = native, 1


@home.post('/products/<int:pid>/preferred-unit')
def preference(pid):
    unit=request.form.get('unit','')
    if unit and unit not in DISPLAY_UNITS:
        abort(400)
    with SessionLocal.begin() as s:
        product=s.get(Product,pid)
        if not product:
            abort(404)
        product.preferred_unit=unit or None
        flash(f'{product.name} · preferred unit saved.', 'success')
    return redirect(url_for('inventory_management',expanded=pid,_anchor=f'pref-{pid}'))


@home.get('/')
def index():
    from erp.recommendations import GROUPS, muse
    today = date.today()
    with SessionLocal() as s:
        batches = stock(s)
        recent = list(s.scalars(select(Batch.product_id).join(Transaction,Transaction.batch_id==Batch.id).where(
            Transaction.transaction_type=='consume',Transaction.source!='cook')
            .order_by(Transaction.id.desc()).limit(60)))
        quick = [b for b in batches if b.quantity and usable_for_normal_allocation(b)]
        def rank(b):
            return (recent.index(b.product_id) if b.product_id in recent else 100,
                    b.quantity_unit.lower() not in ('item','items','portion','portions'),
                    b.storage_location=='freezer', not b.is_opened,
                    date_fields(b)[0] or date_fields(b)[1] or date.max,b.product.name)
        quick.sort(key=rank)
        favourites = {}
        for b in quick:
            quick_units(b)
            if b.shortcut_unit:
                favourites.setdefault(b.product_id,b.id)
        meals = []
        for row in s.scalars(select(Entry).where(Entry.day==today).order_by(Entry.id)):
            name = s.get(Recipe,row.recipe_id).name if row.recipe_id else s.get(Product,row.product_id).name
            meals.append((row,name))
        meals.sort(key=lambda pair:SLOTS.index(pair[0].slot))
        by_id={b.id:b for b in quick}
        return render_template('home.html',advice_groups=GROUPS,muse_topics=list(muse.MIX),quick=quick,hot=[by_id[k] for k in favourites.values()],
                               groups=group_dates(batches,today),cooks=recent_cooks(s),meals=meals,units=DISPLAY_UNITS)


def latest(s,bid):
    return s.scalar(select(Transaction).filter_by(batch_id=bid).order_by(Transaction.id.desc()))


@home.post('/quick/<int:bid>')
def consume(bid):
    try:
        with SessionLocal.begin() as s:
            s.execute(text('BEGIN IMMEDIATE'))
            b = s.get(Batch,bid)
            if not b or not usable_for_normal_allocation(b) or current_stamp(s,b) != request.form.get('stamp'):
                raise ValueError('Batch changed or past use-by. Check current stock.')
            unit = request.form['unit']
            if unit not in DISPLAY_UNITS and unit!=b.quantity_unit:
                raise ValueError('Choose a supported unit.')
            qty = float(request.form['quantity'])
            change_stock_in_session(s,bid,qty,unit,TransactionType.CONSUME,'quick')
            s.flush()
            tx=latest(s,bid)
            detail=f' ({-tx.quantity_delta:.5g} {tx.quantity_unit})' if unit!=tx.quantity_unit else ''
            message = (tx.id, f'Logged {qty:g} {unit}{detail} · {b.product.name}')
        flash(message,'undo')
    except ValueError as exc:
        flash(str(exc),'error')
    return redirect('/')


@home.post('/quick/undo/<int:tid>')
def undo(tid):
    try:
        with SessionLocal.begin() as s:
            s.execute(text('BEGIN IMMEDIATE'))
            tx=s.get(Transaction,tid)
            if not tx or tx.source!='quick' or tx.transaction_type!='consume' or latest(s,tx.batch_id)!=tx:
                raise ValueError('Stock changed since that entry. Check inventory.')
            change_stock_in_session(s,tx.batch_id,tx.quantity_before,tx.quantity_unit,
                                    TransactionType.CORRECT,'undo',f'Undo quick entry {tid}',
                                    uncertainty=tx.quantity_uncertainty_before)
            # Keep the audited before/after fields aligned with the restored measurement.
            s.flush()
            correction=latest(s,tx.batch_id)
            for attr,old in [('mass',tx.mass_before_g),('mass_uncertainty',tx.mass_uncertainty_before_g)]:
                before=getattr(correction,attr+'_before_g')
                setattr(tx.batch,attr+'_g',old)
                setattr(correction,attr+'_after_g',old)
                setattr(correction,attr+'_delta_g',old-before if old is not None and before is not None else None)
        flash('Entry undone.','success')
    except ValueError as exc:
        flash(str(exc),'error')
    return redirect('/')


@home.route('/tasks',methods=['GET','POST'])
def tasks():
    minutes = request.args.get('minutes',5,type=int)
    if minutes not in (1,5,10):
        minutes=5
    if request.method=='POST':
        try:
            with SessionLocal.begin() as s:
                s.execute(text('BEGIN IMMEDIATE'))
                b=s.get(Batch,int(request.form['batch']))
                if not b or current_stamp(s,b) != request.form.get('stamp'):
                    raise ValueError('Batch changed. Check again.')
                field=request.form['field']
                if field=='quantity':
                    change_stock_in_session(s,b.id,float(request.form['value']),b.quantity_unit,
                                            TransactionType.CORRECT,'stocktake')
                elif field in ('use_by_date','best_before_date','review_date'):
                    value=date.fromisoformat(request.form['value'])
                    if field=='review_date' and value<=date.today():
                        raise ValueError('Choose a future date to check again.')
                    if field!='review_date' and b.review_date and b.review_date<=date.today():
                        b.review_date=None
                    setattr(b,field,value)
                    if field!='review_date':
                        b.expiry_date=b.use_by_date or b.best_before_date
                        b.expiry_type='use_by' if b.use_by_date else 'best_before'
                else:
                    raise ValueError('Unknown task')
            flash('Saved.','success')
        except ValueError as exc:
            flash(str(exc),'error')
        return redirect(url_for('home.tasks',minutes=minutes))
    with SessionLocal() as s:
        suggestions=[]
        today=date.today()
        jobs=plan_actions.followups(s)
        active=stock(s)
        ids={b.id for b in active}
        for bid,kind in jobs:
            if kind=='count' and bid not in ids:
                zero=s.get(Batch,bid)
                zero.form_stamp=current_stamp(s,zero)
                active.append(zero)
        for b in active:
            use,best,est,review=date_fields(b)
            if use and use<today:
                continue
            if (b.id,'count') in jobs:
                suggestions.append((-2,b,'Plan · check the packet and count what remains',30))
            elif (b.id,'review') in jobs:
                suggestions.append((-1,b,'Plan · review this batch and set the next check',30))
            elif b.quantity is None or ((b.quantity_uncertainty or 0) >= .2*b.quantity
                                      and b.quantity_source!='stocktake'):
                suggestions.append((0,b,'Count remaining stock',30))
            elif not (use or best) and (not review or review<=today):
                suggestions.append((1 if b.storage_location=='fridge' else 2,b,'Check the package date',20))
            elif review and review<=today:
                suggestions.append((1,b,'Review this batch',30))
        suggestions.sort(key=lambda r:(r[0],r[1].id))
        selected=[]
        budget=minutes*60
        for row in suggestions:
            if row[-1]<=budget:
                selected.append(row)
                budget-=row[-1]
        return render_template('tasks.html',rows=selected,minutes=minutes,today=today)


@home.get('/meals')
def meal_history():
    page = request.args.get('page',1,type=int)
    if not 1 <= page <= 1000000:
        abort(404)
    size = 20
    with SessionLocal() as s:
        rows = recent_cooks(s,size+1,(page-1)*size)
    if page>1 and not rows:
        abort(404)
    return render_template('meal_history.html', cooks=rows[:size],
                           older=len(rows)>size, page=page)


@home.route('/cooked/<uuid:token>',methods=['GET','POST'])
def summary(token):
    key=str(token)
    with SessionLocal() as s:
        event=s.scalar(select(Event).filter_by(kind='cooked',context_id=key))
        if not event:
            abort(404)
        recipe=s.get(Recipe,event.details['recipe_id'])
        rows=list(s.scalars(select(Transaction).where(Transaction.note=='Cook '+key,
                          Transaction.source=='cook').order_by(Transaction.id)))
        used=[t for t in rows if t.transaction_type=='consume']
        saved=[t for t in rows if t.transaction_type=='add']
        if request.method=='POST':
            chosen=set(request.form.getlist('product'))
            names={t.batch.product.name for t in used if str(t.batch.product_id) in chosen}
        else:
            current={t.id:latest(s,t.batch_id) for t in used}
            low=[]
            for pid,product in {t.batch.product_id:t.batch.product for t in used}.items():
                available=[b for b in product.batches if usable_for_normal_allocation(b)]
                if all(b.quantity is not None and b.quantity <= (b.quantity_uncertainty or 0)
                       for b in available):
                    low.append(product.name)
            return render_template('summary.html',recipe=recipe,recorded_name=event.details.get('recipe_name'),used=used,saved=saved,
                                   current=current,low=low,token=key,
                                   products={t.batch.product_id:t.batch.product.name for t in used})
    existing={i.name.casefold() for i in shopping.list_items() if not i.checked and i.source!='stock_check'}
    for name in names:
        if name.casefold() not in existing:
            shopping.add_manual(name)
    return redirect(url_for('shopping_page'))


@home.post('/cooked/<uuid:token>/correct/<int:tid>')
def correct_cook(token,tid):
    """Append a correction only while this cook is the latest batch activity."""
    try:
        with SessionLocal.begin() as s:
            s.execute(text('BEGIN IMMEDIATE'))
            tx=s.get(Transaction,tid)
            if (not tx or tx.source!='cook' or tx.transaction_type!='consume'
                    or tx.note!='Cook '+str(token) or latest(s,tx.batch_id)!=tx):
                raise ValueError('Stock has changed. Check the current batch in Inventory.')
            amount=float(request.form['used'])
            if not 0<=amount<=tx.quantity_before:
                raise ValueError('Enter an amount between zero and the original stock.')
            change_stock_in_session(s,tx.batch_id,tx.quantity_before-amount,tx.quantity_unit,
                                    TransactionType.CORRECT,'cook_correction',
                                    f'Correction for cook {token} transaction {tid}')
        flash('Stock corrected. The original cook is preserved below.','success')
    except ValueError as exc:
        flash(str(exc),'error')
    return redirect(url_for('home.summary',token=token))


@home.post('/recommend')
def recommend():
    from flask import jsonify
    from erp import recommendations
    body=request.get_json(silent=True)
    if not isinstance(body,dict):
        abort(400)
    with SessionLocal() as s:
        options, info = recommendations.collect(s)
    response=jsonify(recommendations.choose(options,info,body))
    response.headers['Cache-Control']='no-store'
    return response
