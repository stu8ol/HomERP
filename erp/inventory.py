import logging
import math
from datetime import date

from sqlalchemy import select, func
from sqlalchemy.orm import selectinload

from erp.database import SessionLocal
from erp.models import Product, Batch, Transaction, TransactionType
from erp.quantity import Q

logger = logging.getLogger("homerp.inventory")

# Relative uncertainty defaults used until product-specific AI enrichment or
# household observations provide better values. These are operational
# assumptions, not laboratory specifications.
DEFAULT_MEASUREMENT_UNCERTAINTY = {
    "scale": 0.02,
    "measuring_jug": 0.05,
    "measuring_spoon": 0.20,
    "counted": 0.0,
    "estimated": 0.40,
    "receipt": 0.03,
    "camera": 0.25,
}

# If a conversion factor exists but its uncertainty has not yet been enriched,
# use a conservative fallback rather than treating it as exact.
DEFAULT_CONVERSION_RELATIVE_UNCERTAINTY = {
    "unit_mass": 0.25,
    "density": 0.10,
}


def _linear_add(*values):
    """Add absolute uncertainty bounds conservatively (not in quadrature)."""
    return sum(abs(float(value or 0.0)) for value in values)


def measurement_method_for_unit(unit):
    """Infer the likely household measurement method from a quantity unit."""
    unit = str(unit).strip().lower()
    spoon_units = {
        "au_tsp", "au_tbsp", "tsp", "teaspoon", "teaspoons",
        "tbsp", "tablespoon", "tablespoons",
    }
    if unit in spoon_units:
        return "measuring_spoon"
    try:
        dimension = Q(1, unit).dim
        if dimension in {Q(1, "item").dim, Q(1, "portion").dim}:
            return "counted"
        if dimension == Q(1, "g").dim:
            return "scale"
        if dimension == Q(1, "ml").dim:
            return "measuring_jug"
    except Exception:
        pass
    return "estimated"


def _measurement_method(product, source="manual", unit=None, method=None):
    if method:
        return method
    if source in {"camera", "photo_scan"}:
        return "camera"
    if source == "receipt":
        # A receipt generally gives a package/label quantity, not a kitchen
        # measurement. Keep counted packages exact; use a modest allowance for
        # receipt-derived weights.
        inferred = measurement_method_for_unit(unit) if unit else "estimated"
        return "counted" if inferred == "counted" else "receipt"
    if source in {"estimated", "inventory_scan", "photo_estimate", "cook"}:
        return "estimated"
    return measurement_method_for_unit(unit) if unit else "estimated"


def measurement_uncertainty_fraction(product, method):
    """Return a validated relative uncertainty fraction for a product/method."""
    profile = getattr(product, "measurement_uncertainty", None) or {}
    value = profile.get(method)
    if value is None:
        value = DEFAULT_MEASUREMENT_UNCERTAINTY.get(method, 0.40)
    value = float(value)
    if not math.isfinite(value) or value < 0 or value > 1:
        raise ValueError(f"Invalid measurement uncertainty for method {method!r}")
    return value


def transaction_uncertainty(quantity, product, method, conversion_relative_uncertainty=0.0):
    """Absolute uncertainty in the transaction quantity's target unit."""
    quantity = abs(float(quantity))
    measurement = measurement_uncertainty_fraction(product, method)
    conversion = abs(float(conversion_relative_uncertainty or 0.0))
    return quantity * _linear_add(measurement, conversion)


def _factor_uncertainty(value, uncertainty, factor_name):
    if uncertainty is not None:
        return abs(float(uncertainty))
    fraction = DEFAULT_CONVERSION_RELATIVE_UNCERTAINTY[factor_name]
    return abs(float(value)) * fraction


def _mass_uncertainty_for_quantity(product, quantity, unit, quantity_uncertainty):
    """Convert native-unit uncertainty into an absolute mass uncertainty."""
    q = Q(quantity, unit)
    uq = abs(float(quantity_uncertainty or 0.0))
    if q.dim == Q(1, "g").dim:
        return float(Q(uq, unit).to("g").magnitude)
    if q.dim == Q(1, "ml").dim and product.density_g_ml is not None:
        density = float(product.density_g_ml)
        density_u = _factor_uncertainty(density, product.density_uncertainty_g_ml, "density")
        quantity_ml = abs(float(Q(quantity, unit).to("ml").magnitude))
        uncertainty_ml = abs(float(Q(uq, unit).to("ml").magnitude))
        return _linear_add(uncertainty_ml * density, quantity_ml * density_u)
    if q.dim == Q(1, "item").dim and product.unit_mass_g is not None:
        unit_mass = float(product.unit_mass_g)
        unit_mass_u = _factor_uncertainty(unit_mass, product.unit_mass_uncertainty_g, "unit_mass")
        return _linear_add(uq * unit_mass, abs(float(quantity)) * unit_mass_u)
    return None


def _initial_quantity_uncertainty(product, quantity, unit, source="manual", method=None):
    resolved = _measurement_method(product, source, unit, method)
    return abs(float(quantity)) * measurement_uncertainty_fraction(product, resolved)


def initialise_legacy_uncertainties():
    """Seed uncertainty for existing batches created before v0.8.4.

    Only NULL values are populated. Existing measured or previously calculated
    uncertainties are never overwritten, making this safe on every startup.
    """
    updated = 0
    with SessionLocal.begin() as session:
        batches = list(session.scalars(select(Batch).where(Batch.quantity.is_not(None))))
        for batch in batches:
            changed = False
            if batch.quantity_uncertainty is None:
                batch.quantity_uncertainty = _initial_quantity_uncertainty(
                    batch.product, batch.quantity, batch.quantity_unit,
                    batch.quantity_source or "manual"
                )
                changed = True
            if batch.mass_uncertainty_g is None:
                batch.mass_uncertainty_g = _mass_uncertainty_for_quantity(
                    batch.product, batch.quantity, batch.quantity_unit,
                    batch.quantity_uncertainty
                )
                changed = True
            if changed:
                updated += 1
    logger.info("Initialised uncertainty for %s legacy inventory batches", updated)
    return updated


def _validate_quantity(quantity):
    quantity = float(quantity)
    if not math.isfinite(quantity) or quantity < 0:
        raise ValueError("Quantity must be finite and non-negative")
    return quantity


def _validate_inventory_unit(unit):
    valid_dimensions = {
        Q(1, "g").dim,
        Q(1, "ml").dim,
        Q(1, "item").dim,
        Q(1, "portion").dim
    }
    if Q(1, unit).dim not in valid_dimensions:
        raise ValueError(f"Invalid inventory unit: {unit}")


def _estimate_mass(product, quantity, unit):
    q = Q(quantity, unit)
    if q.dim == Q(1, "g").dim:
        return float(q.to("g").magnitude)
    if q.dim == Q(1, "ml").dim and product.density_g_ml is not None:
        mass = q * Q(product.density_g_ml, "g/ml")
        return float(mass.to("g").magnitude)
    if q.dim == Q(1, "item").dim and product.unit_mass_g is not None:
        mass = q * Q(product.unit_mass_g, "g/item")
        return float(mass.to("g").magnitude)
    return None


def _batch_state(batch):
    return {
        "is_opened": batch.is_opened,
        "opened_on": batch.opened_on.isoformat() if batch.opened_on else None,
        "storage_location": batch.storage_location,
        "expiry_date": batch.expiry_date.isoformat() if batch.expiry_date else None,
    }


def _record_transaction(
    session, batch, transaction_type, quantity_before, mass_before,
    source, note, state_before=None,
    quantity_uncertainty_before=None, mass_uncertainty_before_g=None,
    introduced=0.0, introduced_g=0.0,
):
    quantity_after = batch.quantity
    delta = (
        quantity_after - quantity_before
        if quantity_before is not None and quantity_after is not None else None
    )
    q_unc_after = batch.quantity_uncertainty
    m_unc_after = batch.mass_uncertainty_g
    q_unc_delta = (
        q_unc_after - quantity_uncertainty_before
        if q_unc_after is not None and quantity_uncertainty_before is not None else None
    )
    m_unc_delta = (
        m_unc_after - mass_uncertainty_before_g
        if m_unc_after is not None and mass_uncertainty_before_g is not None else None
    )
    session.add(Transaction(
        batch_id=batch.id,
        transaction_type=transaction_type.value,
        quantity_before=quantity_before,
        quantity_after=quantity_after,
        quantity_delta=delta,
        quantity_unit=batch.quantity_unit,
        mass_before_g=mass_before,
        mass_after_g=batch.mass_g,
        quantity_uncertainty_before=quantity_uncertainty_before,
        quantity_uncertainty_after=q_unc_after,
        quantity_uncertainty_introduced=introduced,
        mass_uncertainty_introduced_g=introduced_g,
        quantity_uncertainty_delta=q_unc_delta,
        mass_uncertainty_before_g=mass_uncertainty_before_g,
        mass_uncertainty_after_g=m_unc_after,
        mass_uncertainty_delta_g=m_unc_delta,
        source=source,
        note=note,
        state_before=state_before,
        state_after=_batch_state(batch),
    ))


def _validate_package(is_opened, opened_on):
    if is_opened is not None and not isinstance(is_opened, bool):
        raise ValueError("Package status must be True, False or None")
    if opened_on is not None and (type(opened_on) is not date or
                                 is_opened is not True or opened_on > date.today()):
        raise ValueError("Opening date requires opened status and cannot be in the future")


def _create_product(session, name, preferred_unit=None, default_storage=None):
    name = " ".join(name.split())
    if not name or len(name) > 200:
        raise ValueError("Enter a product name (1–200 characters)")
    if preferred_unit is not None:
        _validate_inventory_unit(preferred_unit)
    if session.scalar(select(Product.id).where(func.lower(Product.name) == name.lower()).limit(1)) is not None:
        raise ValueError("Product already exists. Use Add batch instead.")
    product = Product(name=name, preferred_unit=preferred_unit, default_storage=default_storage)
    session.add(product)
    session.flush()
    return product


def create_product(name, preferred_unit=None, default_storage=None):
    with SessionLocal.begin() as session:
        product_id = _create_product(session, name, preferred_unit, default_storage).id
    logger.info("Created product %s", product_id)
    return product_id


def _add_batch(session, product, quantity, unit, acquired_on=None,
               expiry_date=None, storage_location=None, source="manual", note=None,
               is_opened=None, opened_on=None, retained_kind=None, expiry_type=None,
               expiry_source=None, measurement_method=None):
    quantity = _validate_quantity(quantity)
    if quantity == 0:
        raise ValueError("Added quantity must be positive")
    _validate_inventory_unit(unit)
    _validate_package(is_opened, opened_on)

    quantity_uncertainty = _initial_quantity_uncertainty(
        product, quantity, unit, source, measurement_method
    )
    mass = _estimate_mass(product, quantity, unit)
    mass_uncertainty = _mass_uncertainty_for_quantity(
        product, quantity, unit, quantity_uncertainty
    )
    batch = Batch(
        product=product, quantity=quantity, quantity_unit=unit,
        quantity_uncertainty=quantity_uncertainty,
        mass_g=mass, mass_uncertainty_g=mass_uncertainty,
        acquired_on=acquired_on, expiry_date=expiry_date,
        storage_location=storage_location or product.default_storage,
        quantity_source=source, is_opened=is_opened, opened_on=opened_on,
        retained_kind=retained_kind, expiry_type=expiry_type,
        expiry_source=expiry_source,
    )
    if expiry_date is not None and expiry_type == 'estimated':
        batch.estimated_expiry_date = expiry_date
    elif acquired_on and product.shelf_life_days is not None:
        from datetime import timedelta
        batch.estimated_expiry_date = acquired_on + timedelta(days=max(0, product.shelf_life_days))
        if expiry_date is None:
            batch.expiry_date = batch.estimated_expiry_date
            batch.expiry_type = 'estimated'
            batch.expiry_source = 'product_shelf_life'
    session.add(batch)
    session.flush()
    _record_transaction(
        session, batch, TransactionType.ADD, 0, 0, source, note,
        quantity_uncertainty_before=0, mass_uncertainty_before_g=0,
        introduced=quantity_uncertainty, introduced_g=mass_uncertainty
    )
    return batch.id


def add_stock(product_id, quantity, unit, acquired_on=None, expiry_date=None,
              storage_location=None, source="manual", note=None, is_opened=None,
              opened_on=None, measurement_method=None):
    with SessionLocal.begin() as session:
        product = session.get(Product, product_id)
        if product is None:
            raise ValueError(f"Unknown product {product_id}")
        batch_id = _add_batch(
            session, product, quantity, unit, acquired_on, expiry_date,
            storage_location, source, note, is_opened, opened_on,
            measurement_method=measurement_method
        )
    logger.info("Added batch %s: %s %s", batch_id, quantity, unit)
    return batch_id


def create_product_with_stock(name, quantity, unit, acquired_on=None, expiry_date=None,
                              storage_location=None, source="manual", note=None,
                              is_opened=None, opened_on=None, measurement_method=None):
    with SessionLocal.begin() as session:
        product = _create_product(session, name, unit, storage_location)
        batch_id = _add_batch(
            session, product, quantity, unit, acquired_on, expiry_date,
            storage_location, source, note, is_opened, opened_on,
            measurement_method=measurement_method
        )
    logger.info("Created product %s and batch %s", name, batch_id)
    return batch_id


def set_package_status(batch_id, is_opened, opened_on=None, source="manual", note=None):
    _validate_package(is_opened, opened_on)
    with SessionLocal.begin() as session:
        batch = session.get(Batch, batch_id)
        if batch is None:
            raise ValueError(f"Unknown batch {batch_id}")
        before = _batch_state(batch)
        q_unc_before, m_unc_before = batch.quantity_uncertainty, batch.mass_uncertainty_g
        batch.is_opened = is_opened
        batch.opened_on = opened_on
        if before == _batch_state(batch):
            return False
        kind = TransactionType.OPEN if is_opened is True and before["is_opened"] is not True else TransactionType.PACKAGE_STATUS
        _record_transaction(
            session, batch, kind, batch.quantity, batch.mass_g, source, note, before,
            q_unc_before, m_unc_before
        )
    logger.info("Updated package status for batch %s", batch_id)
    return True


def move_stock(batch_id, quantity, unit, storage_location, expiry_date=None,
               source="manual", note=None):
    """Move stock in its native unit, splitting quantity and uncertainty proportionally."""
    quantity = _validate_quantity(quantity)
    if quantity <= 0 or storage_location not in {"fridge", "freezer", "cupboard", "counter"}:
        raise ValueError("Enter a positive quantity and valid destination")
    if expiry_date is not None and type(expiry_date) is not date:
        raise ValueError("Invalid expiry date")
    with SessionLocal.begin() as session:
        batch = session.get(Batch, batch_id)
        if batch is None or batch.quantity is None or unit != batch.quantity_unit:
            raise ValueError("Move requires known stock in its native unit")
        if quantity > batch.quantity or storage_location == batch.storage_location:
            raise ValueError("Insufficient stock or unchanged location")

        before = _batch_state(batch)
        old_qty, old_mass = batch.quantity, batch.mass_g
        old_q_unc, old_m_unc = batch.quantity_uncertainty, batch.mass_uncertainty_g
        if quantity == old_qty:
            target = batch
        else:
            fraction = quantity / old_qty
            target = Batch(
                product_id=batch.product_id, quantity=quantity, quantity_unit=unit,
                acquired_on=batch.acquired_on, retained_kind=batch.retained_kind,
                is_opened=batch.is_opened, opened_on=batch.opened_on,
                quantity_source=batch.quantity_source,
                mass_g=batch.mass_g * fraction if batch.mass_g is not None else None,
                mass_uncertainty_g=batch.mass_uncertainty_g * fraction if batch.mass_uncertainty_g is not None else None,
                quantity_uncertainty=batch.quantity_uncertainty * fraction if batch.quantity_uncertainty is not None else None,
            )
            batch.quantity -= quantity
            if batch.mass_g is not None:
                batch.mass_g *= (1 - fraction)
            if batch.mass_uncertainty_g is not None:
                batch.mass_uncertainty_g *= (1 - fraction)
            if batch.quantity_uncertainty is not None:
                batch.quantity_uncertainty *= (1 - fraction)
            session.add(target)
        target.storage_location = storage_location
        target.expiry_date = expiry_date
        target.estimated_expiry_date = expiry_date
        target.expiry_type = "estimated" if expiry_date else None
        target.expiry_source = source if expiry_date else None
        target.expiry_uncertainty_days = None
        session.flush()
        if target is not batch:
            _record_transaction(
                session, batch, TransactionType.MOVE, old_qty, old_mass, source,
                f"Moved to batch {target.id}. {note or ''}"[:500], before,
                old_q_unc, old_m_unc
            )
            _record_transaction(
                session, target, TransactionType.MOVE, 0, 0, source,
                f"Moved from batch {batch.id}. {note or ''}"[:500],
                quantity_uncertainty_before=0, mass_uncertainty_before_g=0
            )
        else:
            _record_transaction(
                session, batch, TransactionType.MOVE, old_qty, old_mass, source,
                note, before, old_q_unc, old_m_unc
            )
        target_id = target.id
    logger.info("Moved stock from batch %s to batch %s", batch_id, target_id)
    return target_id


def _change_stock(batch_id, quantity, unit, transaction_type, source="manual",
                  note=None, uncertainty=None, measurement_method=None):
    with SessionLocal.begin() as session:
        return change_stock_in_session(
            session, batch_id, quantity, unit, transaction_type, source, note,
            uncertainty=uncertainty, measurement_method=measurement_method
        )


def change_stock_in_session(session, batch_id, quantity, unit, transaction_type,
                            source="manual", note=None, uncertainty=None,
                            measurement_method=None):
    quantity = _validate_quantity(quantity)
    batch = session.get(Batch, batch_id)
    if batch is None:
        raise ValueError(f"Unknown batch {batch_id}")

    state_before = _batch_state(batch)
    before = batch.quantity
    mass_before = batch.mass_g
    q_unc_before = batch.quantity_uncertainty
    m_unc_before = batch.mass_uncertainty_g

    from erp.conversions import convert
    conversion = convert(quantity, unit, batch.quantity_unit, batch.product, batch)
    converted = conversion['quantity']
    method = _measurement_method(batch.product, source, unit, measurement_method)

    if transaction_type == TransactionType.CORRECT:
        after = converted
        q_unc_after = (
            abs(float(uncertainty)) if uncertainty is not None
            else _initial_quantity_uncertainty(batch.product, converted, batch.quantity_unit, source, method)
        )
    else:
        if before is None:
            raise ValueError("Current quantity is unknown")
        if converted == 0:
            raise ValueError("Removal must be positive")
        if converted > before:
            raise ValueError("Insufficient stock")
        after = before - converted
        if q_unc_before is None:
            q_unc_before = _initial_quantity_uncertainty(
                batch.product, before, batch.quantity_unit,
                batch.quantity_source or "manual"
            )
        transaction_u = (
            abs(float(uncertainty)) if uncertainty is not None
            else transaction_uncertainty(converted, batch.product, method, conversion["relative_uncertainty"])
        )
        q_unc_after = _linear_add(q_unc_before, transaction_u)

    if not math.isfinite(q_unc_after) or q_unc_after < 0:
        raise ValueError("Invalid transaction uncertainty")

    # Preserve the observation even when the batch is exhausted or recounted.
    introduced = q_unc_after if transaction_type == TransactionType.CORRECT else transaction_u
    introduced_g = _mass_uncertainty_for_quantity(
        batch.product, converted, batch.quantity_unit, introduced
    )
    batch.quantity = after
    batch.quantity_source = source
    batch.quantity_uncertainty = 0.0 if after == 0 else q_unc_after

    if after == 0:
        batch.mass_g = 0.0
        batch.mass_uncertainty_g = 0.0
    else:
        if before is not None and before > 0 and mass_before is not None and transaction_type != TransactionType.CORRECT:
            batch.mass_g = mass_before * after / before
        else:
            batch.mass_g = _estimate_mass(batch.product, after, batch.quantity_unit)
        batch.mass_uncertainty_g = _mass_uncertainty_for_quantity(
            batch.product, after, batch.quantity_unit, batch.quantity_uncertainty
        )

    _record_transaction(
        session, batch, transaction_type, before, mass_before, source, note,
        state_before, q_unc_before, m_unc_before,
        introduced=introduced, introduced_g=introduced_g
    )
    return after


def consume_stock(batch_id, quantity, unit, source="manual", note=None,
                  uncertainty=None, measurement_method=None):
    return _change_stock(batch_id, quantity, unit, TransactionType.CONSUME,
                         source, note, uncertainty, measurement_method)


def discard_stock(batch_id, quantity, unit, source="manual", note=None,
                  uncertainty=None, measurement_method=None):
    return _change_stock(batch_id, quantity, unit, TransactionType.DISCARD,
                         source, note, uncertainty, measurement_method)


def correct_stock(batch_id, quantity, unit, source="manual", note=None,
                  uncertainty=None, measurement_method=None):
    return _change_stock(batch_id, quantity, unit, TransactionType.CORRECT,
                         source, note, uncertainty, measurement_method)


def print_inventory():
    with SessionLocal() as session:
        products = session.scalars(
            select(Product).options(selectinload(Product.batches)).order_by(Product.name)
        ).all()
        print("\n===== HomERP Inventory =====")
        for product in products:
            print(f"\n{product.name}")
            for batch in product.batches:
                quantity = (
                    f"{batch.quantity:g} {batch.quantity_unit}"
                    if batch.quantity is not None else "Unknown quantity"
                )
                expiry = batch.expiry_date.isoformat() if batch.expiry_date else "Unknown"
                print(f"  Batch {batch.id}: {quantity} | Expiry: {expiry} | Storage: {batch.storage_location}")
        print("\n============================")
