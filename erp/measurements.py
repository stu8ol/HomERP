"""Persist household conversion measurements and update product estimates."""
import math
from statistics import mean, stdev
from sqlalchemy import select
from erp.database import SessionLocal
from erp.models import Product, ConversionMeasurement


def record_unit_mass(product_id: int, units_count: float, total_mass_g: float, note: str | None = None):
    """Record a weighed group of identical units and refresh the local product factor."""
    units_count, total_mass_g = float(units_count), float(total_mass_g)
    if not math.isfinite(units_count) or units_count <= 0:
        raise ValueError('Number of units must be positive.')
    if not math.isfinite(total_mass_g) or total_mass_g <= 0:
        raise ValueError('Total measured mass must be positive.')
    with SessionLocal.begin() as s:
        product = s.get(Product, int(product_id))
        if product is None:
            raise ValueError('Product not found.')
        row = ConversionMeasurement(product_id=product.id, measurement_type='unit_mass',
            units_count=units_count, total_mass_g=total_mass_g, note=(note or '').strip() or None,
            source='household_measurement')
        s.add(row)
        s.flush()
        observations = list(s.scalars(select(ConversionMeasurement).where(
            ConversionMeasurement.product_id == product.id,
            ConversionMeasurement.measurement_type == 'unit_mass')))
        # Weighted mean preserves the information in group measurements.
        total_units = sum(x.units_count for x in observations)
        avg = sum(x.total_mass_g for x in observations) / total_units
        per_observation = [x.total_mass_g / x.units_count for x in observations]
        uncertainty = stdev(per_observation) if len(per_observation) > 1 else max(avg * 0.20, 1.0)
        product.unit_mass_g = avg
        product.unit_mass_uncertainty_g = uncertainty
        return {'product_id': product.id, 'product_name': product.name,
                'measurement_count': len(observations), 'units_measured': total_units,
                'average_unit_mass_g': avg, 'uncertainty_g': uncertainty}


def measurement_summary(product_id: int):
    with SessionLocal() as s:
        rows = list(s.scalars(select(ConversionMeasurement).where(
            ConversionMeasurement.product_id == product_id,
            ConversionMeasurement.measurement_type == 'unit_mass')))
        if not rows:
            return {'count': 0, 'units': 0, 'average_g': None}
        units = sum(r.units_count for r in rows)
        return {'count': len(rows), 'units': units,
                'average_g': sum(r.total_mass_g for r in rows) / units}
