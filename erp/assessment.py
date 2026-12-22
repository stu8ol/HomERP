"""Allocate recipe requirements without mutating stock."""
import math
from datetime import date

from erp.database import SessionLocal
from erp.models import Batch
from erp.resolution import resolve_quantity
from erp.plan_actions import stamp
from erp.inventory import measurement_method_for_unit, transaction_uncertainty
from erp.expiry import date_fields, assess_expiry, usable_for_normal_allocation

LOW_CONFIDENCE_MESSAGE = "Low-confidence stock: please check the quantity before committing this recipe."


from erp import history
from erp.models import Product
from erp.milk import candidates, kind


def assess(rows, token=None, recipe_id=None):
    remaining = {}
    remaining_uncertainty = {}
    result = []
    with SessionLocal.begin() as s:
        assessment = history.begin(s, 'cook', token, recipe_id=recipe_id)
        for row in rows:
            low_confidence = False
            batches = []
            before = {}
            conversions = {}
            allocations, issues, estimates = [], [], []
            qty, pid = row['quantity'], row['product_id']
            if qty is None:
                issues.append('Quantity to taste: enter actual amount or omit')
            elif not math.isfinite(qty) or qty < 0:
                raise ValueError('Invalid requirement')
            elif qty > 0:
                if not pid:
                    issues.append('No matching product')
                else:
                    product = s.get(Product, pid)
                    if not product:
                        raise ValueError('Unknown product')
                    eligible = row.get('eligible_ids') if row.get('allow_split',True) else None
                    if not eligible or eligible[0]!=pid:
                        eligible = [pid]
                    if kind(product.name) and row.get('allow_split', True):
                        batches = candidates(product, s.query(Batch).all())
                    else:
                        batches = s.query(Batch).filter(Batch.product_id.in_(eligible)).all()
                    batches.sort(key=lambda b: (
                        b.storage_location == 'freezer',
                        b.product_id != pid, not b.is_opened if kind(product.name) else False,
                        (date_fields(b)[0] or date_fields(b)[1] or date_fields(b)[2]) is None,
                        date_fields(b)[0] or date_fields(b)[1] or date_fields(b)[2] or date.max,
                        b.id,
                    ))
                    left = qty
                    low_confidence = False
                    for b in batches:
                        available = remaining.setdefault(b.id, b.quantity or 0)
                        batch_uncertainty = remaining_uncertainty.setdefault(
                            b.id, b.quantity_uncertainty if b.quantity_uncertainty is not None else 0.0
                        )
                        if available > 0:
                            before[b.id] = dict(available=available, uncertainty=batch_uncertainty)
                        if available <= 0 or left <= 1e-8:
                            continue
                        if not usable_for_normal_allocation(b):
                            issues.append('Past use-by date: stock not allocated')
                            continue
                        try:
                            c = resolve_quantity(left, row['unit'], b.quantity_unit, b.product, b, row.get('name') or row.get('ingredient_name'))
                        except ValueError:
                            continue
                        conversions[b.id] = c
                        need = c['quantity']
                        if need <= 0:
                            continue

                        method = measurement_method_for_unit(row['unit'])
                        take = min(available, need)
                        take_uncertainty = transaction_uncertainty(
                            take, b.product, method, c.get('relative_uncertainty', 0.0)
                        )

                        # If the planned allocation reaches beyond the conservative
                        # lower bound, ask the user to verify stock. Do not expose
                        # numerical uncertainty in the UI.
                        conservative_available = max(0.0, available - batch_uncertainty)
                        if take > 0 and conservative_available + 1e-8 < take + take_uncertainty:
                            low_confidence = True

                        if b.product_id not in eligible:
                            issues.append('Confirm use of ' + b.product.name)
                        allocations.append(dict(product_name=b.product.name,
                            batch_id=b.id, quantity=take, expected=b.quantity,
                            unit=b.quantity_unit, uncertainty=take_uncertainty,
                        ))
                        remaining[b.id] -= take
                        remaining_uncertainty[b.id] = batch_uncertainty + take_uncertainty
                        left *= 1 - take / need
                        if c['estimated']:
                            estimates.append(c['basis'])
                        if b.storage_location == 'freezer':
                            issues.append('Frozen stock: check thawing')
                        status, message = assess_expiry(b)
                        if status in {'past_best_before', 'past_estimate', 'review_due', 'approaching'}:
                            if (status in {'past_best_before','review_due'} and
                                (row.get('checked_batches') or {}).get(str(b.id))==stamp(b)):
                                allocations[-1]['plan_check']=message
                            else:
                                issues.append(message)
                    if left > 1e-8:
                        issues.append(f'{left:.4g} {row["unit"]} not allocated (stock or conversion missing)')
                    elif low_confidence:
                        issues.append(LOW_CONFIDENCE_MESSAGE)
            result.append(dict(
                allocations=allocations,
                issues=list(dict.fromkeys(issues)),
                estimates=list(dict.fromkeys(estimates)),
            ))
            prediction = history.snapshot(s.get(Product, pid) if pid else None, batches)
            prediction.update(remaining=before, conversions=conversions)
            decision = ('check' if LOW_CONFIDENCE_MESSAGE in issues else
                        'short' if any('not allocated' in msg for msg in issues) else
                        'review' if issues else 'omitted' if qty == 0 else 'enough')
            item = history.record(s, assessment, row, decision, prediction, result[-1].copy())
            result[-1]['history_id'] = item.id
            if decision == 'check':
                result[-1]['check'] = True
    return result
