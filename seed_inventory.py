import logging
from datetime import date, timedelta

from sqlalchemy import select

from erp.database import Base, engine, SessionLocal
from erp.models import Product, Batch, PhysicalType, Unit
from erp.logging_config import setup_logging
from erp.quantity import Q


setup_logging()
logger = logging.getLogger("homerp.seed")


def seed_inventory():

    Base.metadata.create_all(bind=engine)

    today = date.today()

    with SessionLocal.begin() as session:

        # Prevent accidental duplicate inventory
        existing = session.scalar(select(Product.id).limit(1))

        if existing is not None:
            logger.warning("Products already exist. Seeding cancelled.")
            return

        cucumber = Product(
            name="Cucumber",
            physical_type=PhysicalType.ITEM.value,
            preferred_unit=Unit.ITEM.value,
            unit_mass_g=150,
            unit_mass_uncertainty_g=30,
            default_storage="fridge",
            shelf_life_days=7,
            shelf_life_uncertainty_days=2
        )

        olive_oil = Product(
            name="Olive oil",
            physical_type=PhysicalType.LIQUID.value,
            preferred_unit=Unit.GRAM.value,
            density_g_ml=0.91,
            default_storage="cupboard"
        )

        flour = Product(
            name="Flour",
            physical_type=PhysicalType.POWDER.value,
            preferred_unit=Unit.GRAM.value,
            default_storage="cupboard"
        )

        butter = Product(
            name="Butter",
            physical_type=PhysicalType.BULK.value,
            preferred_unit=Unit.GRAM.value,
            default_storage="fridge"
        )

        session.add_all([
            cucumber, olive_oil, flour, butter
        ])

        batches = [
            Batch(
                product=cucumber,
                quantity=2,
                quantity_unit="item",
                quantity_uncertainty=0,
                mass_g=300,
                acquired_on=today - timedelta(days=6),
                expiry_date=today + timedelta(days=1),
                expiry_uncertainty_days=2,
                expiry_type="estimated_freshness",
                storage_location="fridge",
                quantity_source="manual",
                expiry_source="estimate"
            ),
            Batch(
                product=cucumber,
                quantity=4,
                quantity_unit="item",
                quantity_uncertainty=0,
                mass_g=600,
                acquired_on=today,
                expiry_date=today + timedelta(days=7),
                expiry_uncertainty_days=2,
                expiry_type="estimated_freshness",
                storage_location="fridge",
                quantity_source="manual",
                expiry_source="estimate"
            ),
            Batch(
                product=olive_oil,
                quantity=500,
                quantity_unit="ml",
                mass_g=(
                    Q(500, "ml") * Q(0.91, "g/ml")
                ).to("g").magnitude,
                storage_location="cupboard",
                quantity_source="manual"
            ),
            Batch(
                product=flour,
                quantity=750,
                quantity_unit="g",
                mass_g=750,
                storage_location="cupboard",
                quantity_source="manual"
            ),
            Batch(
                product=butter,
                quantity=250,
                quantity_unit="g",
                mass_g=250,
                storage_location="fridge",
                quantity_source="manual"
            )
        ]

        session.add_all(batches)

    logger.info("Created 4 products and 5 inventory batches")


if __name__ == "__main__":
    seed_inventory()
