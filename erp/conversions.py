"""Convert recipe quantities using product properties and actual batch mass."""
import math
from erp.quantity import Q
from erp.database import SessionLocal
from erp.models import Batch


def convert(quantity, source, target, product, batch=None):
    quantity = float(quantity)
    if not math.isfinite(quantity) or quantity < 0:
        raise ValueError('Invalid quantity')
    q = Q(quantity, source)
    try:
        return dict(quantity=float(q.to(target).magnitude), estimated=False, relative_uncertainty=0, basis='same dimension')
    except Exception:
        pass
    units = ('g', 'ml', 'item')
    def base(unit):
        for u in units:
            if Q(1,unit).dim == Q(1,u).dim: return u
        raise ValueError('Unsupported conversion dimension')
    a,b = base(source),base(target)
    mass = product.unit_mass_g
    mu = product.unit_mass_uncertainty_g
    basis = 'product estimate'
    if batch is not None and batch.quantity_unit == 'item' and batch.quantity and batch.mass_g and batch.mass_uncertainty_g is not None:
        mass = batch.mass_g / batch.quantity
        mu = batch.mass_uncertainty_g / batch.quantity
        basis = 'batch mass'
    density = product.density_g_ml
    du = product.density_uncertainty_g_ml
    factors = {'g':(1,0),'ml':(density,du),'item':(mass,mu)}
    f,fu = factors[a]; t,tu = factors[b]
    if any(v is None or not math.isfinite(v) or v<=0 for v in (f,t)):
        raise ValueError('Missing density or item mass; enter actual quantity manually')
    result = Q(float(q.to(a).magnitude)*f/t,b).to(target).magnitude
    uncertainty = None if fu is None or tu is None else math.hypot(fu/f,tu/t)
    return dict(quantity=float(result),estimated=True,relative_uncertainty=uncertainty,basis=basis)


def convert_for_batch(quantity, source, batch_id):
    with SessionLocal() as s:
        batch=s.get(Batch,int(batch_id))
        if batch is None: raise ValueError('Unknown batch')
        return convert(quantity,source,batch.quantity_unit,batch.product,batch)
