"""Regression cases for the five-day planner using isolated in-memory stock."""
from datetime import timedelta
import pytest
from test_trial import db, today, days, Entry, build
from erp import forecast, recipes, shopping, planner
from erp.models import Batch, Product
from erp.plan_rules import planning_conversion


def add_product(s,name,quantity,unit,**dates):
    p = Product(name=name,preferred_unit=unit)
    s.add(p)
    s.flush()
    b = Batch(product=p,quantity=quantity,quantity_unit=unit,**dates)
    s.add(b)
    return b


def plan(factory, ingredients, scale=1):
    rid = recipes.create_recipe(dict(name='Chicken soup',ingredients=[
        dict(ingredient_name=name,quantity=n,quantity_unit=u) for name,n,u in ingredients]))
    with factory.begin() as s:
        s.add(Entry(day=today,slot='Lunch',recipe_id=rid,amount=scale))


def preview(factory):
    with factory() as s:
        return forecast.simulate(s,s.query(Entry).all(),days,planner.SLOTS)


def soup(factory):
    with factory.begin() as s:
        add_product(s,'Potatoes, white',2,'kg')
        add_product(s,'Green beans',200,'g')
        add_product(s,'Fresh coriander',1,'item')
        chicken = add_product(s,'Whole chicken',1,'item',acquired_on=today-timedelta(days=2))
        chicken.product.shelf_life_days = 3
        add_product(s,'Carrots',5,'item',best_before_date=today-timedelta(days=17))
        add_product(s,'Chicken stock cube',4,'item')
        add_product(s,'Cumin, powder',20,'g',best_before_date=today-timedelta(days=7))
        add_product(s,'Salt, table',200,'g')
        add_product(s,'Black pepper',25,'g')
    plan(factory,[('Potatoes',3,'item'),('Green beans',.5,'cup'),('Green lentils',.5,'cup'),
        ('Coriander, fresh',15,'g'),('Whole chicken',.5,'item'),('Carrots',3,'item'),
        ('Chicken stock cube',1,'item'),('Cumin powder',2.218,'g'),
        ('Salt',11.828,'g'),('Black pepper',2.218,'g')],.25)


def test_soup_ten_to_three(db):
    factory,c = db
    soup(factory)
    meal = preview(factory)['signals'][today,'Lunch']
    assert [r['ingredient_name'] for r in meal['short']] == ['Green lentils']
    assert [r['ingredient_name'] for r in meal['checks']] == ['Whole chicken','Carrots']
    assert meal['covered'] == 7
    assert 'missing use-by' in meal['checks'][0]['detail']
    assert f'estimate {days[1]:%d %b}' in meal['checks'][0]['detail']
    html = c.get('/plan').text
    assert 'Assumptions and advisories' in html and 'Homer’s estimate' in html
    build(c)
    assert {(i.name,i.source) for i in shopping.list_items()} == {
        ('Green lentils','recipe'),('Carrots','stock_check'),('Whole chicken','stock_check')}
    with factory() as s:
        assert all(b.product.unit_mass_g is None and b.product.density_g_ml is None
                   for b in s.query(Batch))
        assert s.query(Batch).filter_by(quantity_unit='kg').one().quantity == 2


def test_directional_and_shared_stock(db):
    factory,c = db
    with factory.begin() as s:
        add_product(s,'Tomatoes',0,'item')
        add_product(s,'Heirloom tomatoes',2,'item')
        add_product(s,'Coriander, ground',50,'g')
    plan(factory,[('Tomatoes',2,'item'),('Heirloom tomatoes',1,'item'),
                  ('Cherry tomatoes',1,'item'),('Fresh coriander',1,'item')])
    assert [r['decision'] for r in preview(factory)['rows']] == ['enough','buy','buy','buy']


def test_saved_density_and_batch_weight_win(db):
    factory,_ = db
    with factory.begin() as s:
        b = add_product(s,'Green beans',100,'g')
        b.product.density_g_ml = .8
        assert planning_conversion('au_cup',b)['quantity'] == pytest.approx(200)
        herb = add_product(s,'Fresh coriander',1,'item',mass_g=60,mass_uncertainty_g=3)
        assert planning_conversion('g',herb)['quantity'] == pytest.approx(1/60)


def test_marginal_estimate_and_unknown_conversion_are_checks(db):
    factory,c = db
    with factory.begin() as s:
        add_product(s,'Green beans',115,'g')
        add_product(s,'Mystery',5,'item',use_by_date=days[4])
    plan(factory,[('Green beans',1,'au_cup'),('Mystery',5,'g')])
    rows = preview(factory)['rows']
    assert 'quantity uncertain' in rows[0]['risks']
    assert 'Missing conversion' in rows[1]['detail']
    build(c)
    assert [i.source for i in shopping.list_items()] == ['stock_check']*2


def test_review_cannot_defer_use_by_or_opened_life(db):
    factory,_ = db
    past = today-timedelta(days=1)
    with factory.begin() as s:
        add_product(s,'Carrots',5,'item',best_before_date=past,review_date=days[1])
        add_product(s,'Salt',50,'g',use_by_date=past,review_date=days[2])
        add_product(s,'Black pepper',50,'g',review_date=today)
        b = add_product(s,'Chicken stock cube',5,'item',is_opened=True,opened_on=past,review_date=days[2])
        b.product.opened_shelf_life_days = 0
    plan(factory,[('Carrots',1,'item'),('Salt',1,'g'),('Black pepper',1,'g'),('Chicken stock cube',1,'item')])
    assert [r['decision'] for r in preview(factory)['rows']] == ['enough','buy','check','check']
