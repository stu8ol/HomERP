from datetime import datetime
from uuid import uuid4
from test_v010 import db
from erp import history, recipes, cooking
from erp.models import Recipe


def test_completed_only_and_snapshot(db):
    factory,c=db
    rid=recipes.create_recipe(dict(name='Banana bread',ingredients=[
        dict(ingredient_name='Banana',quantity=1,quantity_unit='item')]))
    with factory.begin() as s:
        history.event(s,'cook_opened',str(uuid4()),recipe_id=rid)
    assert b'completed cook' in c.get('/meals').data
    key=str(uuid4())
    cooking.execute(rid,[dict(batch_id=1,quantity=1,unit='item',expected=6)],[],key)
    with factory.begin() as s:
        s.get(Recipe,rid).name='Renamed'
    for path in ('/','/meals','/cooked/'+key):
        response=c.get(path)
        assert response.status_code==200 and b'Banana bread' in response.data
    assert c.get('/').text.count('class="meal-row"')==1


def populate(factory):
    with factory.begin() as s:
        for n in range(21):
            token=str(uuid4())
            recipe=Recipe(name=f'Dinner {n:02d}')
            s.add(recipe)
            s.flush()
            ids=[]
            if n==20:
                a=history.begin(s,'cook',token)
                for name,bid in [('Rice',1),('Rice',1),('Skipped',2)]:
                    ids.append(history.record(s,a,dict(source=name), 'enough',{},
                        dict(allocations=[dict(batch_id=bid,quantity=1)])).id)
            s.add(history.Event(kind='cooked',context_id=token,created_at=datetime(2026,12,20,14,n),
                  details=dict(recipe_id=recipe.id,inputs=[dict(batch_id=1)],item_ids=ids)))
    return token


def test_legacy_order_links_and_components(db):
    factory,c=db
    token=populate(factory)
    card=c.get('/').text.split('id="recent-meals"')[1]
    assert card.count('class="meal-row"')==3
    assert card.index('Dinner 20')<card.index('Dinner 19')<card.index('Dinner 18')
    assert 'Dinner 17' not in card and '/cooked/'+token in card
    assert card.count('Rice')==1 and 'Skipped' not in card
    first=c.get('/meals').text
    assert first.count('class="meal-row"')==20 and 'Older' in first
    last=c.get('/meals?page=2').text
    assert last.count('class="meal-row"')==1 and 'Dinner 00' in last and 'Newer' in last
    assert c.get('/meals?page=3').status_code==404
