"""Regression cases for embedded recipe ingredient formatting."""
import json
import pytest
from erp.web_recipe import extract,ingredient


@pytest.mark.parametrize('raw,name,qty,unit,note',[
    ('1/2 onion (, diced)','onion',.5,'item','diced'),
    ('2 garlic cloves (, crushed)','garlic cloves',2,'item','crushed'),
    ('400g/ 14 oz beef mince / ground beef ((or lamb))','beef mince',400,'g','or lamb'),
    ('2 tbsp (firmly packed) sugar (or syrup)','sugar',2,'au_tbsp','firmly packed'),
    ('3 tsp sauce ((avoid sweet varieties, Note 4))','sauce',3,'au_tsp','Note 4'),
    ('Pepper (, freshly milled)','Pepper',None,None,'freshly milled'),
    ('Pinch of salt, to taste','salt',None,None,'Pinch'),
    ('1 tbsp vinegar (red wine, apple or rice)','vinegar',1,'au_tbsp','apple'),
])
def test_notes(raw,name,qty,unit,note):
    row=ingredient(raw,True)
    assert row['original_text']==raw
    assert (row['ingredient_name'],row['quantity'],row['quantity_unit'])==(name,qty,unit)
    assert note in row['preparation']


def test_structured_pork_bowl_preview():
    obj={'@type':'Recipe','name':'Pork bowl','recipeIngredient':[
        '500g/ 1 lb pork mince / ground pork ((or turkey))',
        '1/8 tsp red food colouring (, optional (for colour))']}
    page='<script type="application/ld+json">'+json.dumps(obj)+'</script>'
    meat,colour=extract(page,'',True)['ingredients']
    assert meat['ingredient_name']=='pork mince' and meat['quantity']==500
    assert meat['quantity_unit']=='g' and 'ground pork' in meat['preparation']
    assert colour['ingredient_name']=='red food colouring' and colour['is_optional']
    assert colour['quantity']==.125


def test_ambiguous_measure_stays_for_review():
    assert ingredient('2 tbsp / 3 tbsp butter',True)['quantity'] is None
