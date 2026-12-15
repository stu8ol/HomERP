import os
import json
from erp.recipes import create_recipe, get_recipe, list_recipes
from datetime import date
from flask import Flask, render_template, request, redirect, url_for, flash
from sqlalchemy import select, inspect
from sqlalchemy.orm import selectinload
from erp.database import Base, engine, SessionLocal
from erp.models import Product, Batch, Transaction, TransactionType
from erp.inventory import create_product_with_stock, set_package_status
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

@app.get('/compact')
def compact_inventory():
    with SessionLocal() as session:
        rows = session.execute(
            select(Product.name, Batch)
            .join(Batch, Batch.product_id == Product.id)
            .where((Batch.quantity > 0) | Batch.quantity.is_(None))
            .order_by(Product.name, Batch.expiry_date, Batch.id)
        ).all()
        return render_template('compact.html', rows=rows)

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
        quantity = float(request.form['quantity'])
        unit = request.form['unit']
        state = parse_opened()
        storage = request.form.get('storage_location') or None
        if storage not in {None, 'fridge', 'freezer', 'cupboard', 'counter'}:
            raise ValueError('Select a valid storage location.')
        add_stock(int(request.form['product_id']), quantity, unit,
                  acquired_on=date.today(), expiry_date=date.fromisoformat(expiry) if expiry else None,
                  storage_location=storage, note=request.form.get('note') or None, is_opened=state[0], opened_on=state[1])
        flash('New batch added.', 'success')
    except Exception as exc:
        logger.exception('Stock addition failed')
        flash(str(exc) if isinstance(exc, ValueError) else 'Addition failed. See application log.', 'error')
    return redirect(url_for('inventory'))

@app.post('/add-product')
def add_product():
    try:
        name = ' '.join(request.form.get('name', '').split())
        if not name or len(name) > 200:
            raise ValueError('Enter a product name (1–200 characters).')
        quantity = float(request.form.get('quantity', ''))
        unit = request.form['unit']
        storage = request.form.get('storage_location') or None
        if storage not in {None, 'fridge', 'freezer', 'cupboard', 'counter'}:
            raise ValueError('Select a valid storage location.')
        expiry = request.form.get('expiry_date')
        state = parse_opened()
        create_product_with_stock(name, quantity, unit, acquired_on=date.today(),
                                  expiry_date=date.fromisoformat(expiry) if expiry else None,
                                  storage_location=storage, is_opened=state[0], opened_on=state[1])
        flash(f'{name} added to inventory.', 'success')
    except Exception as exc:
        logger.exception('Product creation failed')
        flash(str(exc) if isinstance(exc, ValueError) else 'Product creation failed. See application log.', 'error')
    return redirect(url_for('inventory'))

def parse_opened():
    value = request.form.get('is_opened', '')
    if value not in ('', '0', '1'):
        raise ValueError('Invalid opened status.')
    opened_on = request.form.get('opened_on')
    opened_on = date.fromisoformat(opened_on) if opened_on else None
    if opened_on and (value != '1' or opened_on > date.today()):
        raise ValueError('Opening date requires opened status and cannot be in the future.')
    return (value == "1" if value else None, opened_on)


@app.post('/opened/<int:batch_id>')
def opened(batch_id):
    try:
        state = parse_opened()
        set_package_status(batch_id, *state)
        flash('Opened status updated.', 'success')
    except Exception as exc:
        logger.exception('Opened status update failed')
        flash(str(exc) if isinstance(exc, ValueError) else 'Update failed.', 'error')
    return redirect(url_for('inventory'))


@app.route('/recipes', methods=['GET', 'POST'])
def recipes_page():
    raw = ''
    if request.method == 'POST':
        raw = request.form.get('recipe_json', '')
        try:
            rid = create_recipe(json.loads(raw))
            flash('Recipe saved.', 'success')
            return redirect(url_for('recipe_detail', recipe_id=rid))
        except ValueError as exc:
            flash(str(exc), 'error')
        except Exception:
            logger.exception('Recipe creation failed')
            flash('Recipe creation failed. See log.', 'error')
    return render_template('recipes.html', recipes=list_recipes(), raw=raw)


@app.get('/recipes/<int:recipe_id>')
def recipe_detail(recipe_id):
    from flask import abort
    try:
        recipe = get_recipe(recipe_id)
    except ValueError:
        abort(404)
    return render_template('recipe_detail.html', recipe=recipe)


if __name__ == '__main__':
    Base.metadata.create_all(bind=engine)
    inspector = inspect(engine)
    for table in Base.metadata.sorted_tables:
        missing = set(table.columns.keys()) - {c['name'] for c in inspector.get_columns(table.name)}
        if missing:
            raise RuntimeError(f"Missing columns in {table.name}: {missing}. Run python migrate_v031.py first.")
    app.run(host='0.0.0.0', port=5000, debug=False, threaded=False)
