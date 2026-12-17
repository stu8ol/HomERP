"""Incremental, inspectable product enrichment; never changes stock or expiry dates."""
import hashlib
import json
import math
from datetime import datetime, timedelta
from sqlalchemy import select
from erp.database import SessionLocal, Base, engine
from erp.models import Product, ProductReview, utc_now
from erp.ai import request_json
from erp.enrichment_prompts import DEFAULT_PROMPT

FIELDS=('density_g_ml','density_uncertainty_g_ml','unit_mass_g','unit_mass_uncertainty_g')

def snapshot(p):
    return dict(id=p.id,name=p.name,physical_type=p.physical_type,preferred_unit=p.preferred_unit,**{k:getattr(p,k) for k in FIELDS})

def fingerprint(p, prompt):
    data = {
        "product": snapshot(p),
        "prompt": prompt,
    }

    return hashlib.sha256(
        json.dumps(data, sort_keys=True).encode()
    ).hexdigest()

def review_inventory(force=False, *, apply=True, requester=None, product_ids=None, retry_incomplete=False, prompt=None):
    Base.metadata.create_all(engine, tables=[ProductReview.__table__])
    requester=requester or request_json

    if prompt is None:
        prompt = DEFAULT_PROMPT

    with SessionLocal() as s:
        products = list(s.scalars(select(Product)))
        wanted = set(product_ids) if product_ids is not None else None
        pending = []
        now = datetime.utcnow()
        retry_after = timedelta(days=1)
        for p in products:
            if wanted is not None and p.id not in wanted:
                continue
            r = s.get(ProductReview, p.id)
            changed = force or r is None or r.fingerprint != fingerprint(p, prompt)
            # A null unit-mass estimate is not a completed enrichment result.
            # Retry relevant incomplete products after a cooldown, rather than
            # permanently caching an unsuccessful guess or calling AI on every visit.
            incomplete = retry_incomplete and p.unit_mass_g is None
            retry_due = incomplete and (r is None or r.reviewed_at is None or
                (r.reviewed_at.replace(tzinfo=None) <= now - retry_after))
            if changed or retry_due:
                pending.append((snapshot(p), fingerprint(p, prompt)))
    results=[]
    props={k:{'type':['number','null']} for k in FIELDS}
    props.update(id={'type':'integer'},reason={'type':'string'})
    schema={'type':'object','additionalProperties':False,'required':['products'],'properties':{'products':{'type':'array','items':{'type':'object','additionalProperties':False,'required':list(props),'properties':props}}}}
    for start in range(0,len(pending),15):
        group=pending[start:start+15]; expected={p['id']:f for p,f in group}
        response=requester('inventory_review',prompt,[p for p,f in group],schema)
        rows=response['products']
        if len(rows)!=len(expected) or {r['id'] for r in rows}!=set(expected): raise ValueError('Review returned incorrect product IDs')
        with SessionLocal.begin() as s:
            for row in rows:
                p=s.get(Product,row['id'])
                if p is None or fingerprint(p, prompt)!=expected[row['id']]: continue
                changes={}
                for field,unc in [(FIELDS[0],FIELDS[1]),(FIELDS[2],FIELDS[3])]:
                    v,u=row[field],row[unc]
                    if getattr(p,field) is None and all(isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x) and x>0 for x in (v,u)) and (field!='density_g_ml' or v<=3):
                        changes[field]=v
                        if getattr(p,unc) is None: changes[unc]=u
                results.append(dict(product_id=p.id,product_name=p.name,**{k:row[k] for k in FIELDS},reason=row['reason'],applied=changes if apply else {}))
                if apply:
                    for k,v in changes.items(): setattr(p,k,v)
                    old=s.get(ProductReview,p.id)
                    provenance=dict(old.applied) if old else {}
                    provenance.update(changes)
                    s.merge(ProductReview(product_id=p.id,fingerprint=fingerprint(p, prompt),suggestions=row,applied=provenance,reviewed_at=utc_now()))
    return results


def list_product_properties():
    Base.metadata.create_all(engine,tables=[ProductReview.__table__])
    with SessionLocal() as s:
        return [dict(**snapshot(p),reviewed_at=r.reviewed_at if r else None,ai_applied=r.applied if r else {},reason=r.suggestions.get('reason') if r else None) for p in s.scalars(select(Product).order_by(Product.name)) for r in [s.get(ProductReview,p.id)]]


def correct_property(product_id, field, value):
    if field not in FIELDS: raise ValueError('Unknown conversion property')
    if value is not None and (not math.isfinite(float(value)) or float(value)<=0): raise ValueError('Expected positive value or None')
    with SessionLocal.begin() as s:
        p=s.get(Product,product_id)
        if p is None: raise ValueError('Unknown product')
        setattr(p,field,None if value is None else float(value))
        r=s.get(ProductReview,product_id)
        if r:
            r.applied={k:v for k,v in r.applied.items() if k!=field}
