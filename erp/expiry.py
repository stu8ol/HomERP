"""Expiry and review-date interpretation shared by HomERP workflows."""
from datetime import date

def date_fields(batch):
    # Compatibility fallback for records created before the four-date model.
    bb = batch.best_before_date
    use_by = batch.use_by_date
    estimate = batch.estimated_expiry_date
    if not (bb or use_by or estimate) and batch.expiry_date:
        kind = (batch.expiry_type or '').lower()
        if kind in {'estimated', 'homer_estimate'}: estimate = batch.expiry_date
        elif kind == 'use_by': use_by = batch.expiry_date
        else: bb = batch.expiry_date
    return use_by, bb, estimate, batch.review_date

def primary_date(batch):
    use_by, bb, estimate, _ = date_fields(batch)
    if use_by: return use_by, 'use-by'
    if bb: return bb, 'best-before'
    if estimate: return estimate, "Homer's estimate"
    return None, None

def assess_expiry(batch, today=None):
    today = today or date.today()
    use_by, bb, estimate, review = date_fields(batch)
    if use_by and use_by < today:
        return 'past_use_by', 'Past use-by date'
    if review and review <= today:
        return 'review_due', 'Review this batch'
    if bb and bb < today:
        if review and review > today:
            return 'past_best_before_deferred', 'Past best-before · review reminder set'
        return 'past_best_before', 'Past best-before date'
    if estimate and estimate < today:
        return 'past_estimate', "Past Homer's estimated date"
    for value, kind in ((use_by, 'use_by'), (bb, 'best_before'), (estimate, 'estimate')):
        if value and (value-today).days <= 3:
            return 'approaching', f'{kind.replace("_", " ").title()} approaching'
    return 'ok', 'No date concern'

def usable_for_normal_allocation(batch, today=None):
    use_by, _, _, _ = date_fields(batch)
    return not (use_by and use_by < (today or date.today()))
