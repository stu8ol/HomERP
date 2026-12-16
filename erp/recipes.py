"""Shared recipe ingestion API. No inventory mutations."""
import math
import logging
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from erp.database import SessionLocal
from erp.models import Recipe, RecipeIngredient, Product
from erp.quantity import Q

logger = logging.getLogger('homerp.recipes')


def _text(value, label, required=False, limit=100000):
    if value is None and not required:
        return None
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f'Invalid {label}')
    value = value.strip()
    if required and not value:
        raise ValueError(f'{label} is required')
    return value or None


def _number(value, label, integer=False):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0 or (integer and value != int(value)):
        raise ValueError(f'Invalid {label}')
    return int(value) if integer else float(value)


def create_recipe(data, recipe_id=None):
    if not isinstance(data, dict):
        raise ValueError('Recipe must be an object')
    rows = data.get('ingredients')
    if not isinstance(rows, list) or not rows:
        raise ValueError('At least one ingredient is required')
    servings = _number(data.get('servings'), 'servings')
    if servings == 0:
        raise ValueError('Servings must be positive')
    recipe = Recipe(name=_text(data.get('name'), 'name', True, 200), servings=servings,
                    prep_time_min=_number(data.get('prep_time_min'), 'prep time', True),
                    cook_time_min=_number(data.get('cook_time_min'), 'cook time', True),
                    **{k: _text(data.get(k), k) for k in ('description','method','source_url','source_name')})
    with SessionLocal.begin() as session:
        if recipe_id is not None:
            existing = session.get(Recipe, recipe_id)
            if existing is None:
                raise ValueError("Unknown recipe")
            for k in ("name", "servings", "description", "method", "source_url", "source_name", "prep_time_min", "cook_time_min"):
                setattr(existing, k, getattr(recipe, k))
            recipe = existing
            recipe.ingredients.clear()
        products = session.scalars(select(Product)).all()
        for i, row in enumerate(rows):
            if not isinstance(row, dict):
                raise ValueError('Ingredient must be an object')
            name = _text(row.get('ingredient_name'), 'ingredient name', True, 200)
            qty = _number(row.get('quantity'), 'ingredient quantity')
            unit = _text(row.get('quantity_unit'), 'unit', limit=40)
            if qty is not None:
                if not unit:
                    raise ValueError(f'Unit required for {name}')
                try:
                    if Q(1, unit).dim not in {Q(1,u).dim for u in ('g','ml','item','portion')}:
                        raise ValueError('Unsupported dimension')
                except Exception as exc:
                    raise ValueError(f'Invalid unit for {name}: {unit}') from exc
            pid = row.get('product_id')
            if pid is not None:
                if type(pid) is not int or session.get(Product,pid) is None:
                    raise ValueError(f'Unknown product ID for {name}')
            else:
                matches = [p.id for p in products if p.name.strip().casefold() == name.casefold()]
                pid = matches[0] if len(matches)==1 else None
            optional = row.get('is_optional', False)
            if type(optional) is not bool:
                raise ValueError('is_optional must be boolean')
            recipe.ingredients.append(RecipeIngredient(ingredient_name=name, product_id=pid, quantity=qty, quantity_unit=unit,
                preparation=_text(row.get('preparation'),'preparation'), original_text=_text(row.get('original_text'),'original text'), is_optional=optional, sort_order=i))
        session.add(recipe)
        session.flush()
        rid = recipe.id
    logger.info('%s recipe %s: %s', 'Updated' if recipe_id is not None else 'Created', rid, data['name'])
    return rid


def get_recipe(recipe_id):
    with SessionLocal() as session:
        r = session.get(Recipe, recipe_id, options=[selectinload(Recipe.ingredients)])
        if r is None:
            raise ValueError('Unknown recipe')
        result = {k:getattr(r,k) for k in ('name','description','servings','prep_time_min','cook_time_min','method','source_url','source_name')}
        result['ingredients'] = [{k:getattr(i,k) for k in ('ingredient_name','product_id','quantity','quantity_unit','preparation','original_text','is_optional')} for i in r.ingredients]
        return result


def list_recipes():
    with SessionLocal() as session:
        return [{'id':r.id,'name':r.name,'servings':r.servings} for r in session.scalars(select(Recipe).order_by(Recipe.name,Recipe.id))]
