import logging
import math

from sqlalchemy import select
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


def _record_transaction(
    session,
    batch,
    transaction_type,
    quantity_before,
    mass_before,
    source,
    note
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
        note=note
    )

    session.add(transaction)


def add_stock(
    product_id,
    quantity,
    unit,
    acquired_on=None,
    expiry_date=None,
    storage_location=None,
    source="manual",
    note=None
):

    quantity = _validate_quantity(quantity)

    if quantity == 0:
        raise ValueError("Added quantity must be positive")

    # Validate the supplied unit
    _validate_inventory_unit(unit)

    with SessionLocal.begin() as session:

        product = session.get(Product, product_id)

        if product is None:
            raise ValueError(f"Unknown product {product_id}")

        batch = Batch(
            product=product,
            quantity=quantity,
            quantity_unit=unit,
            mass_g=_estimate_mass(product, quantity, unit),
            acquired_on=acquired_on,
            expiry_date=expiry_date,
            storage_location=(
                storage_location or product.default_storage
            ),
            quantity_source=source
        )

        session.add(batch)
        session.flush()

        _record_transaction(
            session,
            batch,
            TransactionType.ADD,
            0,
            0,
            source,
            note
        )

        batch_id = batch.id

    logger.info(
        "Added batch %s: %s %s",
        batch_id, quantity, unit
    )

    return batch_id


def _change_stock(
    batch_id,
    quantity,
    unit,
    transaction_type,
    source="manual",
    note=None
):

    quantity = _validate_quantity(quantity)

    with SessionLocal.begin() as session:

        batch = session.get(Batch, batch_id)

        if batch is None:
            raise ValueError(f"Unknown batch {batch_id}")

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
            note
        )

    logger.info(
        "%s batch %s: %s -> %s",
        transaction_type.value,
        batch_id,
        before,
        after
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
