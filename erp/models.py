from datetime import date, datetime, timezone
from enum import Enum

from sqlalchemy import ForeignKey, String, Float, Date, DateTime, Boolean, JSON
from sqlalchemy.orm import Mapped, mapped_column, relationship

from erp.database import Base


class PhysicalType(str, Enum):
    LIQUID = "liquid"
    POWDER = "powder"
    ITEM = "item"
    BULK = "bulk"


class Unit(str, Enum):
    GRAM = "g"
    MILLILITRE = "ml"
    ITEM = "item"
    PORTION = "portion"


def utc_now():
    return datetime.now(timezone.utc)

class Product(Base):
    __tablename__ = "products"

    # Identity
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(
        String(200), unique=True, nullable=False
    )

    # Classification
    physical_type: Mapped[str | None] = mapped_column(String(20))
    preferred_unit: Mapped[str | None] = mapped_column(String(20))

    # Conversion properties
    unit_mass_g: Mapped[float | None] = mapped_column(Float)
    unit_mass_uncertainty_g: Mapped[float | None] = mapped_column(Float)

    density_g_ml: Mapped[float | None] = mapped_column(Float)
    density_uncertainty_g_ml: Mapped[float | None] = mapped_column(Float)

    # Relative uncertainty fractions by household measurement method.
    # Example: {"scale": 0.02, "measuring_spoon": 0.20}.
    measurement_uncertainty: Mapped[dict | None] = mapped_column(JSON)

    opened_shelf_life_days: Mapped[float | None] = mapped_column(Float)

    # Storage properties
    default_storage: Mapped[str | None] = mapped_column(String(50))
    shelf_life_days: Mapped[float | None] = mapped_column(Float)
    shelf_life_uncertainty_days: Mapped[float | None] = mapped_column(Float)

    # Metadata
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=utc_now
    )

    # Relationships
    batches: Mapped[list["Batch"]] = relationship(
        back_populates="product"
    )

    def __repr__(self):
        return f"Product(id={self.id}, name={self.name!r})"

class Batch(Base):
    __tablename__ = "batches"

    # Identity
    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("products.id"), nullable=False
    )

    # Quantity in the batch's native base unit
    quantity: Mapped[float | None] = mapped_column(Float)
    quantity_unit: Mapped[str] = mapped_column(String(20))
    quantity_uncertainty: Mapped[float | None] = mapped_column(Float)

    # Normalised mass estimate
    mass_g: Mapped[float | None] = mapped_column(Float)
    mass_uncertainty_g: Mapped[float | None] = mapped_column(Float)

    # Batch-specific brand (a product can have batches from different brands)
    brand: Mapped[str | None] = mapped_column(String(120))

    # Dates and shelf life
    acquired_on: Mapped[date | None] = mapped_column(Date)
    # Legacy effective expiry retained for compatibility with existing workflows.
    expiry_date: Mapped[date | None] = mapped_column(Date)
    best_before_date: Mapped[date | None] = mapped_column(Date)
    use_by_date: Mapped[date | None] = mapped_column(Date)
    estimated_expiry_date: Mapped[date | None] = mapped_column(Date)
    review_date: Mapped[date | None] = mapped_column(Date)
    expiry_uncertainty_days: Mapped[float | None] = mapped_column(Float)
    retained_kind: Mapped[str | None] = mapped_column(String(30))
    expiry_type: Mapped[str | None] = mapped_column(String(30))

    is_opened: Mapped[bool | None] = mapped_column(Boolean)
    opened_on: Mapped[date | None] = mapped_column(Date)

    # Storage
    storage_location: Mapped[str | None] = mapped_column(String(50))

    # Information provenance
    quantity_source: Mapped[str | None] = mapped_column(String(50))
    expiry_source: Mapped[str | None] = mapped_column(String(50))

    # Metadata
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=utc_now, onupdate=utc_now
    )

    # Relationships
    product: Mapped["Product"] = relationship(
        back_populates="batches"
    )

    transactions: Mapped[list["Transaction"]] = relationship(
        back_populates="batch"
    )

    def __repr__(self):
        return (
            f"Batch(id={self.id}, "
            f"product_id={self.product_id}, "
            f"quantity={self.quantity} {self.quantity_unit})"
        )

class TransactionType(str, Enum):
    ADD = "add"
    CONSUME = "consume"
    DISCARD = "discard"
    CORRECT = "correct"
    OPEN = "open"
    PACKAGE_STATUS = "package_status"
    MOVE = "move"


class Transaction(Base):
    __tablename__ = "transactions"

    id: Mapped[int] = mapped_column(primary_key=True)

    batch_id: Mapped[int] = mapped_column(
        ForeignKey("batches.id"),
        nullable=False,
        index=True
    )

    transaction_type: Mapped[str] = mapped_column(
        String(20),
        nullable=False
    )

    quantity_before: Mapped[float | None] = mapped_column(Float)
    quantity_after: Mapped[float | None] = mapped_column(Float)
    quantity_delta: Mapped[float | None] = mapped_column(Float)

    quantity_unit: Mapped[str] = mapped_column(String(20))

    state_before: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    state_after: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))

    mass_before_g: Mapped[float | None] = mapped_column(Float)
    mass_after_g: Mapped[float | None] = mapped_column(Float)

    # Audit trail for conservative uncertainty propagation.
    quantity_uncertainty_before: Mapped[float | None] = mapped_column(Float)
    quantity_uncertainty_after: Mapped[float | None] = mapped_column(Float)
    # New measurement error is independent of the signed change in batch error.
    quantity_uncertainty_introduced: Mapped[float | None] = mapped_column(Float)
    mass_uncertainty_introduced_g: Mapped[float | None] = mapped_column(Float)
    quantity_uncertainty_delta: Mapped[float | None] = mapped_column(Float)
    mass_uncertainty_before_g: Mapped[float | None] = mapped_column(Float)
    mass_uncertainty_after_g: Mapped[float | None] = mapped_column(Float)
    mass_uncertainty_delta_g: Mapped[float | None] = mapped_column(Float)

    source: Mapped[str] = mapped_column(
        String(50),
        default="manual"
    )

    note: Mapped[str | None] = mapped_column(String(500))

    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=utc_now
    )

    batch: Mapped["Batch"] = relationship(
        back_populates="transactions"
    )



class Recipe(Base):
    __tablename__ = 'recipes'
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(String)
    servings: Mapped[float | None] = mapped_column(Float)
    prep_time_min: Mapped[int | None]
    cook_time_min: Mapped[int | None]
    method: Mapped[str | None] = mapped_column(String)
    source_url: Mapped[str | None] = mapped_column(String)
    source_name: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)
    ingredients: Mapped[list['RecipeIngredient']] = relationship(back_populates='recipe', cascade='all, delete-orphan', order_by='RecipeIngredient.sort_order')


class RecipeIngredient(Base):
    __tablename__ = 'recipe_ingredients'
    id: Mapped[int] = mapped_column(primary_key=True)
    recipe_id: Mapped[int] = mapped_column(ForeignKey('recipes.id'), index=True)
    ingredient_name: Mapped[str] = mapped_column(String(200))
    product_id: Mapped[int | None] = mapped_column(ForeignKey('products.id'))
    quantity: Mapped[float | None] = mapped_column(Float)
    quantity_unit: Mapped[str | None] = mapped_column(String(40))
    preparation: Mapped[str | None] = mapped_column(String)
    original_text: Mapped[str | None] = mapped_column(String)
    is_optional: Mapped[bool] = mapped_column(Boolean, default=False)
    sort_order: Mapped[int]
    recipe: Mapped['Recipe'] = relationship(back_populates='ingredients')
    product: Mapped['Product | None'] = relationship()


class ProductAlias(Base):
    __tablename__ = 'product_aliases'
    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey('products.id'), index=True)
    alias: Mapped[str] = mapped_column(String(200))
    normalized_alias: Mapped[str] = mapped_column(String(200), unique=True)
    source: Mapped[str] = mapped_column(String(30), default='manual')
    confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    product: Mapped['Product'] = relationship()


class ProductReview(Base):
    __tablename__ = 'product_reviews'
    product_id: Mapped[int] = mapped_column(ForeignKey('products.id'), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    suggestions: Mapped[dict] = mapped_column(JSON)
    applied: Mapped[dict] = mapped_column(JSON)
    reviewed_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class ConversionMeasurement(Base):
    """A household observation used to improve a product conversion factor."""
    __tablename__ = 'conversion_measurements'
    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey('products.id'), index=True)
    measurement_type: Mapped[str] = mapped_column(String(40), nullable=False)
    units_count: Mapped[float] = mapped_column(Float, nullable=False)
    total_mass_g: Mapped[float] = mapped_column(Float, nullable=False)
    note: Mapped[str | None] = mapped_column(String(300))
    source: Mapped[str] = mapped_column(String(40), default='household_measurement')
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    product: Mapped['Product'] = relationship()
