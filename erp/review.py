"""Incremental, inspectable product enrichment; never changes stock or expiry dates."""
import hashlib
import json
import math
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from erp.database import SessionLocal, Base, engine
from erp.models import Product, ProductReview, utc_now
from erp.ai import request_json
from erp.enrichment_prompts import DEFAULT_PROMPT, COMMON_ENRICHMENT_INSTRUCTIONS

FIELDS = (
    'density_g_ml', 'density_uncertainty_g_ml',
    'unit_mass_g', 'unit_mass_uncertainty_g',
)
MEASUREMENT_OUTPUT_FIELDS = {
    'measurement_uncertainty_scale': 'scale',
    'measurement_uncertainty_measuring_jug': 'measuring_jug',
    'measurement_uncertainty_measuring_spoon': 'measuring_spoon',
    'measurement_uncertainty_estimated': 'estimated',
}

def snapshot(p):
    return dict(
        id=p.id, name=p.name, physical_type=p.physical_type,
        preferred_unit=p.preferred_unit,
        **{k: getattr(p, k) for k in FIELDS},
        measurement_uncertainty=p.measurement_uncertainty or {},
    )


def fingerprint(p, prompt):
    data = {"product": snapshot(p), "prompt": prompt}
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _valid_estimate(value, allow_zero=False):
    return (
        isinstance(value, (int, float)) and not isinstance(value, bool)
        and math.isfinite(value) and (value >= 0 if allow_zero else value > 0)
    )


def review_inventory(force=False, *, apply=True, requester=None, product_ids=None,
                     retry_incomplete=False, prompt=None):
    Base.metadata.create_all(engine, tables=[ProductReview.__table__])
    requester = requester or request_json
    prompt = DEFAULT_PROMPT if prompt is None else prompt
    effective_prompt = f"{prompt}\n\n{COMMON_ENRICHMENT_INSTRUCTIONS}"

    with SessionLocal() as s:
        products = list(s.scalars(select(Product)))
        wanted = set(product_ids) if product_ids is not None else None
        pending = []
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        retry_after = timedelta(days=1)
        for p in products:
            if wanted is not None and p.id not in wanted:
                continue
            r = s.get(ProductReview, p.id)
            changed = force or r is None or r.fingerprint != fingerprint(p, effective_prompt)
            incomplete = retry_incomplete and p.unit_mass_g is None
            retry_due = incomplete and (
                r is None or r.reviewed_at is None
                or r.reviewed_at.replace(tzinfo=None) <= now - retry_after
            )
            if changed or retry_due:
                pending.append((snapshot(p), fingerprint(p, effective_prompt)))

    results = []
    props = {k: {'type': ['number', 'null']} for k in FIELDS}
    props.update({k: {'type': ['number', 'null']} for k in MEASUREMENT_OUTPUT_FIELDS})
    props.update(id={'type': 'integer'}, reason={'type': 'string'})
    schema = {
        'type': 'object', 'additionalProperties': False, 'required': ['products'],
        'properties': {
            'products': {
                'type': 'array',
                'items': {
                    'type': 'object', 'additionalProperties': False,
                    'required': list(props), 'properties': props,
                },
            },
        },
    }

    for start in range(0, len(pending), 15):
        group = pending[start:start + 15]
        expected = {p['id']: fp for p, fp in group}
        response = requester('inventory_review', effective_prompt,
                              [p for p, _ in group], schema)
        rows = response['products']
        if len(rows) != len(expected) or {r['id'] for r in rows} != set(expected):
            raise ValueError('Review returned incorrect product IDs')

        with SessionLocal.begin() as s:
            for row in rows:
                p = s.get(Product, row['id'])
                if p is None or fingerprint(p, effective_prompt) != expected[row['id']]:
                    continue

                changes = {}
                for field, uncertainty_field in (
                    (FIELDS[0], FIELDS[1]), (FIELDS[2], FIELDS[3])
                ):
                    value, uncertainty = row[field], row[uncertainty_field]
                    if (getattr(p, field) is None
                            and _valid_estimate(value)
                            and _valid_estimate(uncertainty)
                            and (field != 'density_g_ml' or value <= 3)):
                        changes[field] = value
                        if getattr(p, uncertainty_field) is None:
                            changes[uncertainty_field] = uncertainty

                profile = dict(p.measurement_uncertainty or {})
                profile_changes = {}
                for output_field, profile_key in MEASUREMENT_OUTPUT_FIELDS.items():
                    value = row[output_field]
                    if profile_key not in profile and _valid_estimate(value, allow_zero=True) and value <= 1:
                        profile[profile_key] = float(value)
                        profile_changes[profile_key] = float(value)
                if profile_changes:
                    changes['measurement_uncertainty'] = profile_changes

                result = dict(
                    product_id=p.id, product_name=p.name,
                    **{k: row[k] for k in FIELDS},
                    measurement_uncertainty=profile_changes,
                    reason=row['reason'], applied=changes if apply else {},
                )
                results.append(result)

                if apply:
                    for key, value in changes.items():
                        if key == 'measurement_uncertainty':
                            merged = dict(p.measurement_uncertainty or {})
                            merged.update(value)
                            p.measurement_uncertainty = merged
                        else:
                            setattr(p, key, value)
                    old = s.get(ProductReview, p.id)
                    provenance = dict(old.applied) if old else {}
                    provenance.update(changes)
                    s.merge(ProductReview(
                        product_id=p.id,
                        fingerprint=fingerprint(p, effective_prompt),
                        suggestions=row,
                        applied=provenance,
                        reviewed_at=utc_now(),
                    ))
    return results


def list_product_properties():
    Base.metadata.create_all(engine, tables=[ProductReview.__table__])
    with SessionLocal() as s:
        return [
            dict(**snapshot(p), reviewed_at=r.reviewed_at if r else None,
                 ai_applied=r.applied if r else {},
                 reason=r.suggestions.get('reason') if r else None)
            for p in s.scalars(select(Product).order_by(Product.name))
            for r in [s.get(ProductReview, p.id)]
        ]


def correct_property(product_id, field, value):
    if field not in FIELDS:
        raise ValueError('Unknown conversion property')
    if value is not None and (not math.isfinite(float(value)) or float(value) <= 0):
        raise ValueError('Expected positive value or None')
    with SessionLocal.begin() as s:
        p = s.get(Product, product_id)
        if p is None:
            raise ValueError('Unknown product')
        setattr(p, field, None if value is None else float(value))
        r = s.get(ProductReview, product_id)
        if r:
            r.applied = {k: v for k, v in r.applied.items() if k != field}
