import os
from datetime import date
from flask import Flask, render_template, request, redirect, url_for, flash
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from erp.database import Base, engine, SessionLocal
from erp.models import Product, Transaction
from erp.inventory import add_stock, consume_stock, discard_stock, correct_stock
from erp.logging_config import setup_logging

app = Flask(__name__)
app.secret_key = os.environ.get('HOMERP_SECRET_KEY') or os.urandom(32)
logger = setup_logging()

@app.get('/')
def inventory():
    with SessionLocal() as session:
        products = session.scalars(select(Product).options(selectinload(Product.batches)).order_by(Product.name)).all()
        history = session.scalars(select(Transaction).options(selectinload(Transaction.batch)).order_by(Transaction.id.desc()).limit(15)).all()
        return render_template('inventory.html', products=products, history=history)

@app.post('/adjust/<int:batch_id>')
def adjust(batch_id):
    operations = {'consume': consume_stock, 'discard': discard_stock, 'correct': correct_stock}
    try:
        operation = operations[request.form['operation']]
        operation(batch_id, float(request.form['quantity']), request.form['unit'], note=request.form.get('note') or None)
        flash('Inventory updated.', 'success')
    except Exception as exc:
        logger.exception('Stock adjustment failed')
        flash(str(exc) if isinstance(exc, ValueError) else 'Adjustment failed. See application log.', 'error')
    return redirect(url_for('inventory'))

@app.post('/add')
def add():
    try:
        expiry = request.form.get('expiry_date')
        add_stock(int(request.form['product_id']), float(request.form['quantity']), request.form['unit'], acquired_on=date.today(), expiry_date=date.fromisoformat(expiry) if expiry else None, note=request.form.get('note') or None)
        flash('New batch added.', 'success')
    except Exception as exc:
        logger.exception('Stock addition failed')
        flash(str(exc) if isinstance(exc, ValueError) else 'Addition failed. See application log.', 'error')
    return redirect(url_for('inventory'))

if __name__ == '__main__':
    Base.metadata.create_all(bind=engine)
    app.run(host='0.0.0.0', port=5000, debug=False, threaded=False)
