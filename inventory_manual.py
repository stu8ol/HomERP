from erp.logging_config import setup_logging
from erp.inventory import consume_stock, print_inventory

from sqlalchemy import select

from erp.database import SessionLocal
from erp.models import Transaction

setup_logging()

consume_stock(
    batch_id=1,
    quantity=1,
    unit="item",
    note="Used in lunch"
)

print_inventory()


with SessionLocal() as session:

    transactions = session.scalars(
        select(Transaction).order_by(Transaction.id)
    ).all()

    for t in transactions:
        print(
            t.id,
            t.transaction_type,
            t.batch_id,
            t.quantity_before,
            t.quantity_after,
            t.quantity_delta,
            t.quantity_unit
        )