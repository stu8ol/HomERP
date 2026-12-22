"""Per-entry choices, provisional inventory and deferred household checks."""
from datetime import date
from sqlalchemy import Column, Integer, String, JSON, select, delete, func
from erp.database import Base
from erp.models import Product, Batch, Transaction, TransactionType
from erp.inventory import _add_batch, _create_product, change_stock_in_session
from erp.matching import normalize
from erp.expiry import date_fields
from erp.resolution import digest, canonical, YIELD



class Choice(Base):
    __tablename__ = 'plan_ingredient_choices'
    entry = Column(Integer, primary_key=True)
    ingredient = Column(String(64), primary_key=True)
    data = Column(JSON, nullable=False)


class FollowUp(Base):
    __tablename__ = 'planner_followups'
    batch = Column(Integer, primary_key=True)
    kind = Column(String(20), primary_key=True)
    data = Column(JSON, nullable=False)


def identity(row):
    return digest([normalize(row['ingredient_name']),row.get('quantity_unit')])


def remove_choices(s, ids):
    s.execute(delete(Choice).where(Choice.entry.in_(list(ids))))


def read_choices(s, entries):
    return {(v.entry,v.ingredient):v.data for v in s.scalars(
        select(Choice).where(Choice.entry.in_([e.id for e in entries])))}


def stamp(b):
    return digest([b.id,b.product_id,b.updated_at.replace(tzinfo=None) if b.updated_at else None,b.quantity,b.quantity_unit,
                   b.quantity_uncertainty,b.is_opened,b.opened_on,*date_fields(b)])


def date_stamp(b):
    return digest([b.product_id,*date_fields(b)])


def record(s, cls, key, data):
    current=s.get(cls, key)
    if current:
        current.data=data
    elif cls is Choice:
        s.add(Choice(entry=key[0],ingredient=key[1],data=data))
    else:
        s.add(FollowUp(batch=key[0],kind=key[1],data=data))


def followups(s):
    """A count stays pending through consumption until measured, even at zero."""
    last_counts=dict(s.execute(select(Transaction.batch_id,func.max(Transaction.id)).where(
        (Transaction.transaction_type=='correct') |
        ((Transaction.transaction_type=='discard') & (Transaction.quantity_after==0))).group_by(Transaction.batch_id)).all())
    out={}
    for job in s.scalars(select(FollowUp)):
        b=s.get(Batch,job.batch)
        if not b:
            continue
        if job.kind=='count':
            if last_counts.get(b.id,0)>job.data['tx']:
                continue
        elif job.data['dates']!=date_stamp(b) or not b.quantity:
            continue
        out[b.id,job.kind]=job.data
    return out


def apply_choices(rows,choices,products):
    for r in rows:
        k=identity(r)
        choice=choices.get((r['entry'],k),{})
        r.update(ingredient_key=k,choice=choice)
        if choice.get('product') in products:
            pid=choice['product']
            r.update(product_id=pid,pool=(pid,),matched=True,suggestion=None,substitute=False,
                     replacement=products[pid].name)
        if choice.get('omit'):
            r.update(omitted=True,quantity=0,suggestion=None)


def check_signature(row, batches):
    return digest([row['day'],row['quantity'],row['product_id'],row['takes'],
                   sorted(row['risks']),[stamp(batches[t['batch_id']]) for t in row['takes']]])


def allowed(row):
    if row['decision']=='review':
        return True
    return (row['decision']=='check' and row['missing']<=1e-8 and
            not any('use-by' in x or 'dairy' in x or 'verify available' in x
                    for x in row['risks']))


def annotate(rows, batches, jobs):
    for r in rows:
        choice=r['choice']
        r['signature']=check_signature(r,batches)
        if r.get('omitted'):
            r.update(decision='enough',detail='Omitted for this meal',missing=0)
            continue
        if r.get('replacement'):
            r['detail']='Using '+r['replacement']+' this time · '+r['detail']
        if allowed(r) and r['signature'] in choice.get('checks',[]):
            r.update(decision='enough',acknowledged=True,detail='Checked · '+r['detail'])
        if r['risks']<={'quantity uncertain'} and r['missing']<=1e-8 and any(
            [r['entry'],r['ingredient_key'],r['quantity'],str(r['day'])] in
            jobs.get((t['batch_id'],'count'),{}).get('covered',[])
            and jobs[t['batch_id'],'count']['stamp']==stamp(batches[t['batch_id']])
            for t in r['takes']):
            r.update(decision='enough',provisional=True,acknowledged=True,detail='Enough confirmed · '+r['detail'])


def plan_total(rows,row):
    same=[r for r in rows if r['ingredient_key']==row['ingredient_key']
          and r['product_id']==row['product_id'] and not r.get('omitted')]
    if not row['quantity_unit'] or any('excluded' in r['risks'] or
        'verify available quantity' in r['risks'] for r in same):
        return 0, []
    return sum(r['missing'] for r in same if r['decision']=='buy'),same


def controls(signals, rows, batches, products, jobs, entries):
    # Revalidate the rendered decision under a write lock on POST.
    state=digest([[e.id,e.recipe_id,e.product_id,e.day,e.slot,e.amount,e.unit] for e in entries]+
                 [[r['entry'],r['ingredient_key'],r['choice'],r['signature'],r['missing'],
                   r.get('suggestion') and r['suggestion']['product_id']] for r in rows])
    actions={}
    for meal in signals.values():
        for r in meal['short']+meal['checks']+meal['resolved']+meal['assumptions']:
            if not r.get('entry'):
                continue
            r['token']=digest([state,r['entry'],r['ingredient_key'],r['pool']])
            actions[r['token']]=r
            r['can_ok']=any(allowed(p) for p in r['parts']) and all(
                allowed(p) or p['decision']=='enough' for p in r['parts'])
            r['can_edit']=any(e.id==r['entry'] and e.recipe_id for e in entries)
            r['extra']=0
            if r['decision']=='buy':
                qty,_=plan_total(rows,r)
                # Never add millilitres of juice as whole fruit.
                p=products.get(r['product_id'])
                if not (p and canonical(r['ingredient_name']) in YIELD and
                        canonical(p.name)==YIELD[canonical(r['ingredient_name'])][0]):
                    r['extra']=qty
            r['undo_count']=next((t['batch_id'] for part in r['parts'] for t in part['takes']
                if (t['batch_id'],'count') in jobs and
                jobs[t['batch_id'],'count']['stamp']==stamp(batches[t['batch_id']])),None)
    return actions


def acknowledge(s,preview,row):
    rows=preview['rows']
    targets=[p for p in row['parts'] if allowed(p)]
    by_batch={t['batch_id'] for p in targets for t in p['takes']}
    changes={}
    for r in rows:
        if not allowed(r):
            continue
        bids={t['batch_id'] for t in r['takes']}
        # Reuse only the same batch review, never a different quantity decision.
        if r not in targets and not (bids and bids<=by_batch and
            r['risks'] <= {'past best-before','review due'}):
            continue
        key=(r['entry'],r['ingredient_key'])
        data=changes.setdefault(key,dict(r['choice']))
        data['checked_batches']={**data.get('checked_batches',{}),
            **{str(bid):stamp(s.get(Batch,bid)) for bid in bids}}
        data['checked_day']=str(r['day'])
        data['checked_amount']=r['quantity']
        data['checks']=list(dict.fromkeys(data.get('checks',[])+[r['signature']]))
        for bid in bids:
            b=s.get(Batch,bid)
            use,best,estimate,review=date_fields(b)
            when=max(date.today(),r['day'])
            if ((best and best<when and not (review and review>when)) or
                    (review and review<=when) or (estimate and estimate<when)
                    or ('unknown date' in r['risks'] and not (use or best or estimate))):
                record(s,FollowUp,(bid,'review'),dict(dates=date_stamp(b)))
    for key,data in changes.items():
        record(s,Choice,key,data)


def add_enough(s,preview,r):
    extra,scope=plan_total(preview['rows'],r)
    if extra<=1e-8 or not r['extra']:
        raise ValueError('Check the available stock before adding more.')
    name=r['ingredient_name']
    unit=r['quantity_unit']
    p=preview['products'].get(r['product_id'])
    if not p:
        p=_create_product(s,name,unit)
    active=[b for b in p.batches if b.quantity is None or b.quantity>0]
    b=active[0] if len(active)==1 else None
    previous_job=followups(s).get((b.id,'count')) if b else None
    from erp.forecast import dates_for
    prior=0
    note='Enough for displayed plan · minimum confirmed, packet count pending'
    if b and b.quantity and b.quantity_unit==unit and not any(
            d and d<max(date.today(),max(x['day'] for x in scope)) for d in dates_for(b)[:3]):
        prior=b.quantity
        old=dict(stamp=stamp(b),source=b.quantity_source,uncertainty=b.quantity_uncertainty,
                 mass=b.mass_g,mass_u=b.mass_uncertainty_g)
        change_stock_in_session(s,b.id,prior+extra,unit,TransactionType.CORRECT,
                                'plan_enough',note,measurement_method='estimated')
    else:
        old=None
        bid=_add_batch(s,p,extra,unit,source='plan_enough',note=note,measurement_method='estimated')
        b=s.get(Batch,bid)
    s.flush()
    tx=s.scalar(select(func.max(Transaction.id)).where(Transaction.batch_id==b.id))

    record(s,FollowUp,(b.id,'count'),dict(tx=tx,stamp=stamp(b),prior=prior,old=old,
        previous=previous_job if prior and previous_job and previous_job['stamp']==old['stamp'] else None,
        covered=[[x['entry'],x['ingredient_key'],x['quantity'],str(x['day'])] for x in scope]))
    return f'Added {extra:.5g} {unit} to #{b.id} {p.name}. Packet check queued.',b.id


def undo_count(s,bid,token):
    b=s.get(Batch,bid)
    task=s.get(FollowUp,(bid,'count'))
    tx=s.scalar(select(func.max(Transaction.id)).where(Transaction.batch_id==bid))
    if not b or not task or task.data['stamp']!=token or stamp(b)!=token or task.data['tx']!=tx:
        raise ValueError('Stock changed since confirmation. Check the packet instead.')
    data=task.data
    old=data['old']
    change_stock_in_session(s,bid,data['prior'],b.quantity_unit,TransactionType.CORRECT,
                            'undo_enough','Undo provisional balance',uncertainty=old['uncertainty'] if old else 0)
    if old:
        b.quantity_source,b.quantity_uncertainty=old['source'],old['uncertainty']
        b.mass_g,b.mass_uncertainty_g=old['mass'],old['mass_u']
    s.flush()
    if data['previous']:
        task.data=dict(data['previous'],stamp=stamp(b),tx=s.scalar(select(func.max(Transaction.id)).where(Transaction.batch_id==bid)))
    else:
        s.delete(task)


def resolve(s,preview,form):
    row=preview['actions'].get(form['token'])
    if not row:
        raise ValueError('The plan or stock changed. Refresh and check again.')
    key=(row['entry'],row['ingredient_key'])
    action=form['action']
    data=dict(row['choice'])
    if action=='enough':
        return add_enough(s,preview,row)
    if action=='ok' and row['can_ok']:
        acknowledge(s,preview,row)
        return 'Checked for this plan.',None
    if action=='restore' and data:
        s.delete(s.get(Choice,key))
        return 'Original requirement restored.',None
    if not row['can_edit']:
        raise ValueError('Only recipe ingredients can be changed here.')
    if action=='omit':
        data={'omit':True}
    elif action=='replace':
        p=s.get(Product,int(form['product_id']))
        if not p:
            raise ValueError('Choose an existing product.')
        data={'product':p.id}
    else:
        raise ValueError('Action unavailable for this requirement.')
    record(s,Choice,key,data)
    return 'Updated this meal only.',None
