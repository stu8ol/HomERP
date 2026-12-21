"""Local observations. Historical identifiers intentionally survive operational deletes."""
from uuid import uuid4
from datetime import datetime
from sqlalchemy import JSON, ForeignKey, select, text
from sqlalchemy.orm import Mapped, mapped_column
from erp import __version__
from erp.database import Base
from erp.models import Batch, Transaction, utc_now


def uid():
    return str(uuid4())


class Assessment(Base):
    __tablename__ = 'assessments'
    id: Mapped[str] = mapped_column(primary_key=True, default=uid)
    created_at: Mapped[datetime] = mapped_column(default=utc_now, index=True)
    version: Mapped[str] = mapped_column(default=__version__)
    kind: Mapped[str]
    context_id: Mapped[str | None] = mapped_column(index=True)
    plan: Mapped[dict] = mapped_column(JSON)


class Item(Base):
    __tablename__ = 'assessment_items'
    id: Mapped[str] = mapped_column(primary_key=True)
    assessment_id: Mapped[str] = mapped_column(ForeignKey('assessments.id'), index=True)
    product_id: Mapped[int | None] = mapped_column(index=True)
    decision: Mapped[str]
    requirement: Mapped[dict] = mapped_column(JSON)
    prediction: Mapped[dict] = mapped_column(JSON)
    result: Mapped[dict] = mapped_column(JSON)


class Event(Base):
    __tablename__ = 'events'
    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(default=utc_now, index=True)
    kind: Mapped[str] = mapped_column(index=True)
    context_id: Mapped[str | None] = mapped_column(index=True)
    item_id: Mapped[str | None] = mapped_column(ForeignKey('assessment_items.id'), index=True)
    details: Mapped[dict] = mapped_column(JSON)


class Trip(Base):
    __tablename__ = 'shopping_trips'
    id: Mapped[str] = mapped_column(primary_key=True)
    finished_at: Mapped[datetime] = mapped_column(default=utc_now)
    items: Mapped[list] = mapped_column(JSON)


def event(s, kind, context=None, item=None, **data):
    s.add(Event(kind=kind, context_id=context, item_id=item, details=data))


def begin(s, kind, context=None, **plan):
    a = Assessment(kind=kind, context_id=context, plan=plan)
    s.add(a)
    s.flush()
    return a


def snapshot(product, batches):
    def fields(obj, names):
        values = {}
        for name in names.split():
            value = getattr(obj, name)
            values[name] = value.isoformat() if hasattr(value, 'isoformat') else value
        return values
    return dict(product=fields(product, 'name unit_mass_g unit_mass_uncertainty_g density_g_ml density_uncertainty_g_ml measurement_uncertainty') if product else None,
                batches=[fields(b, 'id product_id quantity quantity_unit quantity_uncertainty mass_g mass_uncertainty_g storage_location is_opened expiry_date use_by_date best_before_date estimated_expiry_date review_date updated_at')
                         for b in batches if b.quantity is None or b.quantity > 0])


def record(s, assessment, requirement, decision, prediction, result):
    item = Item(id=uid(), assessment_id=assessment.id, product_id=requirement.get('product_id'),
                decision=decision, requirement=requirement, prediction=prediction, result=result)
    s.add(item)
    return item


def line(i):
    return dict(id=i.id, name=i.name, product_id=i.product_id, quantity=i.quantity,
                unit=i.unit, source=i.source, checked=i.checked, item_id=i.history_id, note=i.note,
                buy_on=str(i.buy_on) if i.buy_on else None, need_on=str(i.need_on) if i.need_on else None,
                freeze=bool(i.freeze))


def measure(s, item_id, batch_id, quantity):
    from erp.inventory import change_stock_in_session
    from erp.models import TransactionType
    s.execute(text('BEGIN IMMEDIATE'))
    item = s.get(Item, item_id)
    if not item or item.decision != 'check':
        raise ValueError('Unknown stock check')
    old = next((b for b in item.prediction['batches'] if b['id'] == batch_id), None)
    batch = s.get(Batch, batch_id)
    if (not old or not batch or batch.product_id != old.get('product_id', item.product_id) or
            batch.quantity != old['quantity'] or batch.quantity_unit != old['quantity_unit']
            or batch.updated_at.isoformat() != old['updated_at']):
        raise ValueError('Stock has changed. Refresh the plan before measuring.')
    change_stock_in_session(s, batch_id, quantity, batch.quantity_unit,
                            TransactionType.CORRECT, source='stocktake')
    s.flush()
    tx = s.scalar(select(Transaction).where(Transaction.batch_id == batch_id)
                  .order_by(Transaction.id.desc()).limit(1))
    event(s, 'stocktake', s.get(Assessment, item.assessment_id).context_id, item.id,
          transaction_id=tx.id, batch_id=batch_id, predicted=old['quantity'],
          uncertainty=old['quantity_uncertainty'], measured=batch.quantity, unit=batch.quantity_unit)
