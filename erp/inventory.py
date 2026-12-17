import logging
import math
from datetime import date

from sqlalchemy import select, func
from sqlalchemy.orm import selectinload

from erp.database import SessionLocal
from erp.models import Product
from erp.models import Batch, Transaction, TransactionType
from erp.quantity import Q

logger = logging.getLogger("homerp.inventory")

def _validate_quantity(quantity):
    quantity = float(quantity)

    if not math.isfinite(quantity) or quantity < 0:
        raise ValueError(
            "Quantity must be finite and non-negative"
        )

    return quantity

def _validate_inventory_unit(unit):

    valid_dimensions = {
        Q(1, "g").dim,
        Q(1, "ml").dim,
        Q(1, "item").dim,
        Q(1, "portion").dim
    }

    if Q(1, unit).dim not in valid_dimensions:
        raise ValueError(
            f"Invalid inventory unit: {unit}"
        )


def _estimate_mass(product, quantity, unit):

    q = Q(quantity, unit)

    if q.dim == Q(1, "g").dim:
        return float(q.to("g").magnitude)

    if q.dim == Q(1, "ml").dim:
        if product.density_g_ml is not None:
            mass = q * Q(product.density_g_ml, "g/ml")
            return float(mass.to("g").magnitude)

    if q.dim == Q(1, "item").dim:
        if product.unit_mass_g is not None:
            mass = q * Q(product.unit_mass_g, "g/item")
            return float(mass.to("g").magnitude)

    return None


def _batch_state(batch):
    return {"is_opened": batch.is_opened,
            "opened_on": batch.opened_on.isoformat() if batch.opened_on else None,
            "storage_location": batch.storage_location,
            "expiry_date": batch.expiry_date.isoformat() if batch.expiry_date else None}


def _record_transaction(
    session,
    batch,
    transaction_type,
    quantity_before,
    mass_before,
    source,
    note,
    state_before=None
):

    quantity_after = batch.quantity

    delta = (
        quantity_after - quantity_before
        if quantity_before is not None
        and quantity_after is not None
        else None
    )

    transaction = Transaction(
        batch_id=batch.id,
        transaction_type=transaction_type.value,
        quantity_before=quantity_before,
        quantity_after=quantity_after,
        quantity_delta=delta,
        quantity_unit=batch.quantity_unit,
        mass_before_g=mass_before,
        mass_after_g=batch.mass_g,
        source=source,
        note=note,
        state_before=state_before,
        state_after=_batch_state(batch)
    )

    session.add(transaction)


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
               is_opened=None, opened_on=None, retained_kind=None, expiry_type=None, expiry_source=None):
    quantity = _validate_quantity(quantity)
    if quantity == 0:
        raise ValueError("Added quantity must be positive")
    _validate_inventory_unit(unit)
    _validate_package(is_opened, opened_on)
    batch = Batch(product=product, quantity=quantity, quantity_unit=unit,
                  mass_g=_estimate_mass(product, quantity, unit), acquired_on=acquired_on,
                  expiry_date=expiry_date, storage_location=storage_location or product.default_storage,
                  quantity_source=source, is_opened=is_opened, opened_on=opened_on,
                  retained_kind=retained_kind, expiry_type=expiry_type, expiry_source=expiry_source)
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
    _record_transaction(session, batch, TransactionType.ADD, 0, 0, source, note)
    return batch.id


def add_stock(product_id, quantity, unit, acquired_on=None, expiry_date=None,
              storage_location=None, source="manual", note=None, is_opened=None, opened_on=None):
    with SessionLocal.begin() as session:
        product = session.get(Product, product_id)
        if product is None:
            raise ValueError(f"Unknown product {product_id}")
        batch_id = _add_batch(session, product, quantity, unit, acquired_on, expiry_date,
                              storage_location, source, note, is_opened, opened_on)
    logger.info("Added batch %s: %s %s", batch_id, quantity, unit)
    return batch_id


def create_product_with_stock(name, quantity, unit, acquired_on=None, expiry_date=None,
                              storage_location=None, source="manual", note=None,
                              is_opened=None, opened_on=None):
    with SessionLocal.begin() as session:
        product = _create_product(session, name, unit, storage_location)
        batch_id = _add_batch(session, product, quantity, unit, acquired_on, expiry_date,
                              storage_location, source, note, is_opened, opened_on)
    logger.info("Created product %s and batch %s", name, batch_id)
    return batch_id


def set_package_status(batch_id, is_opened, opened_on=None, source="manual", note=None):
    _validate_package(is_opened, opened_on)
    with SessionLocal.begin() as session:
        batch = session.get(Batch, batch_id)
        if batch is None:
            raise ValueError(f"Unknown batch {batch_id}")
        before = _batch_state(batch)
        batch.is_opened = is_opened
        batch.opened_on = opened_on
        if before == _batch_state(batch):
            return False
        kind = TransactionType.OPEN if is_opened is True and before["is_opened"] is not True else TransactionType.PACKAGE_STATUS
        _record_transaction(session, batch, kind, batch.quantity, batch.mass_g, source, note, before)
    logger.info("Updated package status for batch %s", batch_id)
    return True


def move_stock(batch_id, quantity, unit, storage_location, expiry_date=None,
               source="manual", note=None):
    """Move stock in its native unit, splitting a batch if necessary."""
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
        if quantity == old_qty:
            target = batch
        else:
            fraction = quantity / old_qty
            target = Batch(product_id=batch.product_id, quantity=quantity,
                quantity_unit=unit, acquired_on=batch.acquired_on,
                retained_kind=batch.retained_kind, is_opened=batch.is_opened,
                opened_on=batch.opened_on, quantity_source=batch.quantity_source)
            for field in ("mass_g", "mass_uncertainty_g", "quantity_uncertainty"):
                value = getattr(batch, field)
                if value is not None:
                    setattr(target, field, value * fraction)
                    setattr(batch, field, value * (1 - fraction))
            batch.quantity -= quantity
            session.add(target)
        target.storage_location = storage_location
        target.expiry_date = expiry_date
        target.estimated_expiry_date = expiry_date
        target.expiry_type = "estimated" if expiry_date else None
        target.expiry_source = source if expiry_date else None
        target.expiry_uncertainty_days = None
        session.flush()
        if target is not batch:
            _record_transaction(session, batch, TransactionType.MOVE, old_qty, old_mass,
                source, f"Moved to batch {target.id}. {note or ''}"[:500], before)
            _record_transaction(session, target, TransactionType.MOVE, 0, 0,
                source, f"Moved from batch {batch.id}. {note or ''}"[:500], before)
        else:
            _record_transaction(session, batch, TransactionType.MOVE, old_qty, old_mass,
                source, note, before)
        target_id = target.id
    logger.info("Moved stock from batch %s to batch %s", batch_id, target_id)
    return target_id


def _change_stock(
    batch_id,
    quantity,
    unit,
    transaction_type,
    source="manual",
    note=None
):

    with SessionLocal.begin() as session:
        return change_stock_in_session(session, batch_id, quantity, unit, transaction_type, source, note)


def change_stock_in_session(session, batch_id, quantity, unit, transaction_type, source="manual", note=None):
    quantity = _validate_quantity(quantity)
    batch = session.get(Batch, batch_id)

    if batch is None:
        raise ValueError(f"Unknown batch {batch_id}")

    state_before = _batch_state(batch)
    before = batch.quantity
    mass_before = batch.mass_g

    converted = float(
        Q(quantity, unit)
        .to(batch.quantity_unit)
        .magnitude
    )

    if transaction_type == TransactionType.CORRECT:
        after = converted

    else:
        if before is None:
            raise ValueError("Current quantity is unknown")

        if converted == 0:
            raise ValueError("Removal must be positive")

        if converted > before:
            raise ValueError("Insufficient stock")

        after = before - converted

    batch.quantity = after
    batch.quantity_source = source

    if after == 0:
        batch.mass_g = 0

    elif (
        before is not None
        and before > 0
        and mass_before is not None
    ):
        batch.mass_g = mass_before * after / before

    else:
        batch.mass_g = _estimate_mass(
            batch.product,
            after,
            batch.quantity_unit
        )

    # Previous uncertainties may no longer be valid
    batch.quantity_uncertainty = None
    batch.mass_uncertainty_g = None

    _record_transaction(
        session,
        batch,
        transaction_type,
        before,
        mass_before,
        source,
        note,
        state_before
    )
    return after


def consume_stock(
    batch_id, quantity, unit, source="manual", note=None
):
    return _change_stock(
        batch_id, quantity, unit,
        TransactionType.CONSUME, source, note
    )


def discard_stock(
    batch_id, quantity, unit, source="manual", note=None
):
    return _change_stock(
        batch_id, quantity, unit,
        TransactionType.DISCARD, source, note
    )


def correct_stock(
    batch_id, quantity, unit, source="manual", note=None
):
    return _change_stock(
        batch_id, quantity, unit,
        TransactionType.CORRECT, source, note
    )

def print_inventory():

    with SessionLocal() as session:

        products = session.scalars(
            select(Product)
            .options(selectinload(Product.batches))
            .order_by(Product.name)
        ).all()

        print("\n===== HomERP Inventory =====")

        for product in products:

            print(f"\n{product.name}")

            for batch in product.batches:

                quantity = (
                    f"{batch.quantity:g} {batch.quantity_unit}"
                    if batch.quantity is not None
                    else "Unknown quantity"
                )

                expiry = (
                    batch.expiry_date.isoformat()
                    if batch.expiry_date
                    else "Unknown"
                )

                print(
                    f"  Batch {batch.id}: "
                    f"{quantity} | "
                    f"Expiry: {expiry} | "
                    f"Storage: {batch.storage_location}"
                )

        print("\n============================")
