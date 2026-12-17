"""Allocate recipe requirements without mutating stock."""
from erp.database import SessionLocal
from erp.models import Batch
from erp.conversions import convert
import math
from erp.expiry import date_fields, assess_expiry, usable_for_normal_allocation

def assess(rows):
    remaining = {}
    result = []
    with SessionLocal() as s:
        for row in rows:
            allocations=[]; issues=[]; estimates=[]
            qty=row['quantity']; pid=row['product_id']
            if qty is None: issues.append('Quantity to taste: enter actual amount or omit')
            elif not math.isfinite(qty) or qty<0: raise ValueError('Invalid requirement')
            elif qty>0:
                if not pid: issues.append('No matching product')
                else:
                    batches=s.query(Batch).filter_by(product_id=pid).all()
                    batches.sort(key=lambda b:(b.storage_location=='freezer', (date_fields(b)[0] or date_fields(b)[1] or date_fields(b)[2]) is None, date_fields(b)[0] or date_fields(b)[1] or date_fields(b)[2] or __import__('datetime').date.max,b.id))
                    left=qty
                    for b in batches:
                        available=remaining.setdefault(b.id,b.quantity or 0)
                        if available<=0 or left<=1e-8: continue
                        if not usable_for_normal_allocation(b):
                            issues.append('Past use-by date: stock not allocated')
                            continue
                        try: c=convert(left,row['unit'],b.quantity_unit,b.product,b)
                        except ValueError: continue
                        need=c['quantity']; take=min(available,need)
                        if need<=0: continue
                        allocations.append(dict(batch_id=b.id,quantity=take,expected=b.quantity,unit=b.quantity_unit))
                        remaining[b.id]-=take; left*=1-take/need
                        if c['estimated']: estimates.append(c['basis'])
                        if b.storage_location=='freezer': issues.append('Frozen stock: check thawing')
                        status, message = assess_expiry(b)
                        if status in {'past_best_before', 'past_estimate', 'review_due', 'approaching'}:
                            issues.append(message)
                    if left>1e-8: issues.append(f'{left:.4g} {row["unit"]} not allocated (stock or conversion missing)')
            result.append(dict(allocations=allocations,issues=list(dict.fromkeys(issues)),estimates=list(dict.fromkeys(estimates))))
    return result
