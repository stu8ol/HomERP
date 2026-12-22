"""Convert recipe quantities using product properties and actual batch mass."""
import math
from erp.quantity import Q
from erp.database import SessionLocal
from erp.models import Batch, Product
from erp.milk import kind
from erp.resolution import resolve_quantity

DISPLAY_UNITS = ('g','kg','mg','ml','l','item','portion','au_tsp','au_tbsp','au_cup',
                 'oz','lb','tsp','tbsp','cup')

DEFAULT_CONVERSION_RELATIVE_UNCERTAINTY = {
    "unit_mass": 0.25,
    "density": 0.10,
}


def _relative_factor_uncertainty(value, uncertainty, kind):
    if uncertainty is None:
        return DEFAULT_CONVERSION_RELATIVE_UNCERTAINTY[kind]
    return abs(float(uncertainty)) / abs(float(value))


def convert(quantity, source, target, product, batch=None):
    quantity = float(quantity)
    if not math.isfinite(quantity) or quantity < 0:
        raise ValueError('Invalid quantity')
    q = Q(quantity, source)
    try:
        return dict(quantity=float(q.to(target).magnitude), estimated=False,
                    relative_uncertainty=0.0, basis='same dimension')
    except Exception:
        pass

    units = ('g', 'ml', 'item')

    def base(unit):
        for candidate in units:
            if Q(1, unit).dim == Q(1, candidate).dim:
                return candidate
        raise ValueError('Unsupported conversion dimension')

    a, b = base(source), base(target)
    if product is None:
        raise ValueError('Link a product for cross-unit conversions')
    mass = product.unit_mass_g
    mass_u = product.unit_mass_uncertainty_g
    basis = 'product estimate'
    if (batch is not None and batch.quantity_unit == 'item' and batch.quantity
            and batch.mass_g is not None and batch.mass_uncertainty_g is not None):
        mass = batch.mass_g / batch.quantity
        # Remove uncertainty attributable to the current batch quantity before
        # treating the remainder as uncertainty in the per-item conversion.
        quantity_u = float(getattr(batch, 'quantity_uncertainty', 0.0) or 0.0)
        factor_uncertainty_total = max(
            0.0, float(batch.mass_uncertainty_g) - quantity_u * mass
        )
        mass_u = factor_uncertainty_total / batch.quantity
        basis = 'batch mass'

    density = product.density_g_ml
    density_u = product.density_uncertainty_g_ml
    if density is None and kind(getattr(product, 'name', None)):
        density, density_u = 1.03, 0.02
        basis = 'milk estimate (1.03 g/ml)'
    factors = {'g': (1.0, 0.0, None),
               'ml': (density, density_u, 'density'),
               'item': (mass, mass_u, 'unit_mass')}
    f, fu, fk = factors[a]
    t, tu, tk = factors[b]
    if any(v is None or not math.isfinite(float(v)) or float(v) <= 0 for v in (f, t)):
        raise ValueError('Missing density or item mass; enter actual quantity manually')

    result = Q(float(q.to(a).magnitude) * f / t, b).to(target).magnitude
    relative_uncertainty = 0.0
    if fk is not None:
        relative_uncertainty += _relative_factor_uncertainty(f, fu, fk)
    if tk is not None:
        relative_uncertainty += _relative_factor_uncertainty(t, tu, tk)
    return dict(quantity=float(result), estimated=True,
                relative_uncertainty=relative_uncertainty, basis=basis)


def convert_for_batch(quantity, source, batch_id):
    with SessionLocal() as s:
        batch = s.get(Batch, int(batch_id))
        if batch is None:
            raise ValueError('Unknown batch')
        return convert(quantity, source, batch.quantity_unit, batch.product, batch)


def display_options(ingredients, matches):
    """Only offer transformations supported by confirmed identity and saved data."""
    result = []
    with SessionLocal() as s:
        for row, match in zip(ingredients, matches):
            product = (s.get(Product, match['product_id'])
                       if not match.get('needs_review') and match['relationship'] in ('identity','alias','compatible','derived') else None)
            choices = {}
            if row['quantity'] is not None:
                for unit in DISPLAY_UNITS:
                    try:
                        if match.get('relationship')=='derived' and unit!='item':
                            choices[unit] = convert(row['quantity'],row['quantity_unit'],unit,None)
                        else:
                            choices[unit] = resolve_quantity(row['quantity'],row['quantity_unit'],unit,product,ingredient=row['ingredient_name'])
                    except ValueError:
                        continue
            result.append(choices)
    return result
