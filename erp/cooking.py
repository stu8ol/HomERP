import math
import uuid
from datetime import date, timedelta
from sqlalchemy import select, text
from erp.database import SessionLocal
from erp.models import Product, Batch, TransactionType, Transaction, Recipe
from erp.inventory import change_stock_in_session, _add_batch, _create_product
from erp.quantity import Q


from erp.milk import kind


def catalogue():
    with SessionLocal() as s:
        return [dict(id=p.id,name=p.name,dairy=bool(kind(p.name)),unit_mass_g=p.unit_mass_g,unit_mass_uncertainty_g=p.unit_mass_uncertainty_g,density_g_ml=p.density_g_ml,batches=[dict(id=b.id,quantity=b.quantity,unit=b.quantity_unit,storage=b.storage_location,expiry=str(b.expiry_date or '')) for b in p.batches if b.quantity is not None and b.quantity>0]) for p in s.scalars(select(Product).order_by(Product.name))]


def execute(recipe_id, inputs, outputs, token, item_ids=None):
    if not isinstance(token,str) or len(token)!=36:
        raise ValueError('Invalid cook token')
    uuid.UUID(token)
    note='Cook '+token
    with SessionLocal.begin() as s:
        s.execute(text('BEGIN IMMEDIATE'))
        if s.scalar(select(Transaction.id).where(Transaction.note==note).limit(1)):
            raise ValueError('This cook was already recorded')
        recipe = s.get(Recipe,recipe_id)
        if not recipe:
            raise ValueError('Unknown recipe')
        if not inputs and not outputs:
            raise ValueError('Nothing to record')
        for row in inputs:
            b=s.get(Batch,int(row['batch_id']))
            if b is None or b.quantity != row['expected'] or b.quantity_unit != row['unit']:
                raise ValueError('Stock changed; reload the cook page')
            qty=float(row['quantity'])
            if not math.isfinite(qty) or qty<=0:
                raise ValueError('Invalid consumption')
            change_stock_in_session(s,b.id,qty,b.quantity_unit,TransactionType.CONSUME,'cook',note,
                                    uncertainty=row.get('uncertainty'))
        for row in outputs:
            qty=float(row['quantity']); unit=row['unit']; storage=row['storage']; name=row['name'].strip()
            if storage not in ('fridge','freezer','cupboard','counter'):
                raise ValueError('Invalid output storage')
            p=s.scalar(select(Product).where(Product.name.collate('NOCASE')==name))
            if p is None: p=_create_product(s,name,unit,storage)
            kind=row.get('kind','leftover')
            if kind not in ('leftover','subassembly'): raise ValueError('Invalid retained classification')
            raw=row.get('expiry_days', 2 if storage=='fridge' else None)
            days=None if raw in (None,'') else float(raw)
            if days is not None and (not math.isfinite(days) or days<0 or days>3650 or not days.is_integer()): raise ValueError('Invalid expiry days')
            expiry=date.today()+timedelta(days=int(days)) if days is not None else None
            _add_batch(s,p,qty,unit,acquired_on=date.today(),storage_location=storage,source='cook',note=note,
                       expiry_date=expiry,retained_kind=kind,expiry_type='estimated' if expiry else None,
                       expiry_source='cook_plan' if expiry else None)
        from erp import history
        history.event(s, 'cooked', token, recipe_id=recipe_id, recipe_name=recipe.name, inputs=inputs,
                      outputs=outputs, item_ids=item_ids or [])
    return token
