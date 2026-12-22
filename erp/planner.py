"""Five calendar days of recipe multipliers and individual food quantities."""
from datetime import date, timedelta
from sqlalchemy import delete, Column, Date, Float, ForeignKey, Integer, String, select
from flask import Blueprint, render_template, request, flash, redirect, url_for
from erp.database import Base, SessionLocal
from erp.models import Product, Recipe
from erp.recipes import list_recipes
from erp import shopping, forecast, matching, plan_actions as actions
from erp.conversions import DISPLAY_UNITS

planner = Blueprint('planner', __name__)
SLOTS = ('Breakfast','Lunch','Dinner','Snack')


class Entry(Base):
    __tablename__ = 'meal_plan_entries'
    id = Column(Integer, primary_key=True)
    day = Column(Date, nullable=False, index=True)
    slot = Column(String, nullable=False)
    recipe_id = Column(ForeignKey('recipes.id'))
    product_id = Column(ForeignKey('products.id'))
    amount = Column(Float, nullable=False)
    unit = Column(String)


def window(start):
    return [start + timedelta(days=i) for i in range(5)]


def update(s, days, form):
    entry = None
    if form.get('id'):
        entry = s.get(Entry, int(form['id']))
        if not entry or entry.day not in days:
            raise ValueError('Entry no longer available')
    if entry and form['action']=='remove':
        actions.remove_choices(s,[entry.id])
        s.delete(entry)
        return
    slot = form['slot']
    day = date.fromisoformat(form['day'])
    repeat = int(form.get('repeat',1))
    if slot not in SLOTS or day not in days or not 1 <= repeat <= 5-days.index(day):
        raise ValueError('Choose dates within these five days')
    source, key = form['food'].split('-')
    if source not in ('recipe','product'):
        raise ValueError('Choose a recipe or product')
    recipe = source=='recipe'
    key = int(key)
    if not s.get(Recipe if recipe else Product, key):
        raise ValueError('Food no longer available')
    amount = shopping.positive(form['amount'])
    unit = None if recipe else form['unit']
    if not recipe and unit not in DISPLAY_UNITS:
        raise ValueError('Choose a unit')
    if entry and (entry.recipe_id,entry.product_id)!=((key,None) if recipe else (None,key)):
        actions.remove_choices(s,[entry.id])
    for offset in range(repeat):
        row = entry if offset==0 and entry else Entry()
        row.day, row.slot = day+timedelta(days=offset), slot
        row.recipe_id, row.product_id = (key,None) if recipe else (None,key)
        row.amount, row.unit = amount, unit
        s.add(row)


def demand(s, days):
    plans, extras = [], []
    for row in s.scalars(select(Entry).where(Entry.day.in_(days))):
        if row.recipe_id:
            plans.append((row.recipe_id,row.amount))
        else:
            extras.append(dict(product_id=row.product_id, ingredient_name=s.get(Product,row.product_id).name,
                               quantity=row.amount,quantity_unit=row.unit))
    if not plans and not extras:
        raise ValueError('Add a meal or snack first')
    return plans, extras


@planner.route('/plan', methods=['GET','POST'])
def page():
    today = date.today()
    try:
        start = date.fromisoformat(request.args.get('start',str(today)))
        days = window(start)
    except (ValueError,OverflowError):
        start, days = today, window(today)
    if request.method=='POST':
        try:
            if request.form['action'] in ('ok','replace','omit','restore','enough','undo_count'):
                from sqlalchemy import text
                with SessionLocal.begin() as s:
                    s.execute(text('BEGIN IMMEDIATE'))
                    if request.form['action']=='undo_count':
                        actions.undo_count(s,int(request.form['batch']),request.form['stamp'])
                        message='Provisional stock adjustment undone.'
                    else:
                        entries=list(s.scalars(select(Entry).where(Entry.day.in_(days)).order_by(Entry.id)))
                        preview=forecast.simulate(s,entries,days,SLOTS,swaps=False)
                        message,_=actions.resolve(s,preview,request.form)
                flash(message+' Rebuild shopping to update an existing list.','success')
                return redirect(url_for('planner.page',start=start,focus=request.form.get('focus','')))
            if request.form['action']=='remember':
                pid = int(request.form['product_id'])
                matching.save_alias(request.form['ingredient'],pid,source='planner')
                flash('Saved for all recipes. Rebuild any existing shopping list to update it.','success')
                return redirect(url_for('planner.page',start=start))
            if request.form['action']=='forget':
                matching.delete_alias(int(request.form['alias_id']))
                flash('Removed saved match.','success')
                return redirect(url_for('planner.page',start=start))
            if request.form['action']=='reset':
                if request.form.get('start') != str(start) or request.args.get('start') != str(start):
                    raise ValueError('Refresh the five-day plan before resetting.')
                with SessionLocal.begin() as s:
                    actions.remove_choices(s,s.scalars(select(Entry.id).where(Entry.day.in_(days))))
                    s.execute(delete(Entry).where(Entry.day.in_(days)))
                flash('Five-day plan cleared. Shopping list and inventory unchanged.', 'success')
                return redirect(url_for('planner.page',start=start))
            if request.form['action'] in ('shopping','swap'):
                with SessionLocal.begin() as s:
                    from sqlalchemy import text
                    s.execute(text('BEGIN IMMEDIATE'))
                    entries = list(s.scalars(select(Entry).where(Entry.day.in_(days)).order_by(Entry.id)))
                    if not entries:
                        raise ValueError('Add a meal or snack first')
                    swapping = request.form['action']=='swap'
                    preview = forecast.simulate(s, entries, days, SLOTS, swapping)
                    if not swapping:
                        forecast.publish(s,preview)
                        return redirect(url_for('shopping_page'))
                    choice = next((x for x in preview['swaps'] if x['stamp']==request.form.get('stamp')),None)
                    if not choice:
                        raise ValueError('Plan or stock changed. Review the new suggestions.')
                    for e in entries:
                        if e.id in choice['ids']:
                            e.day = choice['b'] if e.day==choice['a'] else choice['a']
                flash('Meal dates swapped. Rebuild shopping to update the list.','success')
                return redirect(url_for('planner.page',start=start))
            with SessionLocal.begin() as s:
                update(s, days, request.form)
        except (ValueError,KeyError,OverflowError) as exc:
            flash(str(exc),'error')
        except Exception:
            from flask import current_app
            current_app.logger.exception('Planner operation failed')
            flash('Could not save changes. Check the application log.', 'error')
        return redirect(url_for('planner.page',start=start))
    with SessionLocal() as s:
        entries = list(s.scalars(select(Entry).where(Entry.day.in_(days)).order_by(Entry.id)))
        recipes = list_recipes()
        products = list(s.scalars(select(Product).order_by(Product.name)))
        names = {'recipe-'+str(r['id']):r['name'] for r in recipes}
        names.update({'product-'+str(p.id):p.name for p in products})
        return render_template('plan.html', days=days, slots=SLOTS, entries=entries,
                               recipes=recipes, products=products, names=names, aliases=matching.list_aliases(), preview=forecast.simulate(s,entries,days,SLOTS,use_ai=True) if entries else None)
