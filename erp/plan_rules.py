"""Local five-day planning defaults. No changes to product or batch data."""
from datetime import date, timedelta
from math import floor, isfinite
from types import SimpleNamespace

from erp.conversions import convert
from erp.matching import normalize
from erp.milk import kind

# Only reorder words for known foods. Preserve preparation and variety.
VARIETIES = {
    'potato': ('white', 'red', 'washed', 'brushed', 'russet', 'desiree', 'yellow'),
    'tomato': ('heirloom', 'salad', 'cherry', 'roma', 'truss', 'grape'),
    'onion': ('brown', 'red', 'white', 'yellow'),
    'capsicum': ('red', 'green', 'yellow', 'orange'),
}
NAMES = {'salt table':'table salt', 'table salt':'table salt', 'cumin powder':'ground cumin', 'cumin ground':'ground cumin', 'ground cumin':'ground cumin','black pepper':'black pepper','pepper black':'black pepper'}
for food, varieties in VARIETIES.items():
    for noun in (food, food + ('es' if food.endswith('ato') else 's')):
        NAMES[noun] = food
        for variety in varieties:
            for name in (noun+' '+variety, variety+' '+noun):
                NAMES[name] = variety+' '+food
for herb in ('coriander', 'cilantro', 'parsley', 'basil', 'mint', 'dill'):
    NAMES['fresh '+herb] = NAMES[herb+' fresh'] = 'fresh '+herb.replace('cilantro','coriander')
for name in ('green bean','beans green','bean green'):
    NAMES[name] = 'green beans'


def key(name):
    name = normalize(name)
    return NAMES.get(name, name)


def compatible_ids(row, match, products):
    """Pinned varieties stay specific. Generic links may draw from their varieties."""
    pid = match['product_id'] if match['relationship'] in ('identity','alias') or match['method']=='dairy' else None
    wanted = key(row['ingredient_name'])
    if match['method'] == 'explicit' and (
            wanted not in VARIETIES or key(products[pid].name) != wanted):
        return (pid,)
    if match['method'] in ('alias','dairy'):
        return (pid,)
    allowed = {v+' '+wanted for v in VARIETIES.get(wanted, ())}
    if wanted == 'salt' and pid is None:
        allowed.add('table salt')
    if wanted in NAMES.values():
        allowed.add(wanted)
    ids = [i for i,p in products.items() if key(p.name) in allowed]
    ids.sort(key=lambda i:(i != pid, key(products[i].name) != wanted, i))
    return tuple(ids) or (pid,)


# Approximate g/item and g/ml with deliberately broad relative margins.
MASS = {'potato':(180,.4), 'tomato':(130,.45), 'cherry tomato':(16,.5),
        'grape tomato':(12,.5), 'onion':(150,.45), 'capsicum':(160,.45),
        'fresh coriander':(30,.5), 'fresh parsley':(30,.5), 'carrot':(80,.45),
        'carrots':(80,.45)}
DENSITY = {'green beans':(.44,.3), 'green lentils':(.78,.25), 'lentils green':(.78,.25)}


def family(name):
    for food, varieties in VARIETIES.items():
        if name in (v+' '+food for v in varieties):
            return food
    return name


def planning_conversion(source, batch):
    product = batch.product
    try:
        return convert(1, source, batch.quantity_unit, product, batch)
    except ValueError:
        name = key(product.name)
        props = SimpleNamespace(name=product.name, **{
            k:getattr(product,k) for k in ('unit_mass_g','unit_mass_uncertainty_g',
                                           'density_g_ml','density_uncertainty_g_ml')})
        guesses = []
        if props.unit_mass_g is None and (mass := MASS.get(name, MASS.get(family(name)))):
            props.unit_mass_g, relative = mass
            props.unit_mass_uncertainty_g = mass[0]*relative
            guesses.append(f'{mass[0]} g/item' + (' (one bunch)' if name.startswith('fresh ') else ''))
        if props.density_g_ml is None and name in DENSITY:
            props.density_g_ml, relative = DENSITY[name]
            props.density_uncertainty_g_ml = props.density_g_ml*relative
            guesses.append(f'{props.density_g_ml:g} g/ml')
        if not guesses:
            raise
        result = convert(1, source, batch.quantity_unit, props, batch)
        result['basis'] = 'Homer’s estimate · ' + ', '.join(guesses)
        return result


SALT = {'salt','salt table','table salt','sea salt','salt sea','kosher salt'}
SPICES = {'black pepper','pepper black','ground black pepper','pepper black ground',
          'black pepper ground','cumin','cumin powder','ground cumin','cumin ground',
          'powder cumin','paprika','turmeric','cinnamon','coriander ground','ground coriander'}
PANTRY = SALT | SPICES | {'stock cube','chicken stock cube','chicken stock cubes',
    'stock cube chicken','beef stock cube','vegetable stock cube','green lentils',
    'lentils green','dry lentils','dried lentils','dried pasta','spaghetti','rigatoni','rice','oats'}


def acquisition_estimate(b):
    days = b.product.shelf_life_days
    if b.acquired_on and days is not None and isfinite(days) and 0 <= days <= (date.max-b.acquired_on).days:
        return b.acquired_on + timedelta(days=floor(days))


def date_checks(b, when, dates, risks, advice):
    ub, bb, est, review = dates
    name = key(b.product.name)
    sensitive = kind(name) or bool(set(name.split()) & {
        'chicken','poultry','beef','fish','pork','salmon','lamb','turkey','mince','prawns'})
    if sensitive and name not in PANTRY and not ub:
        risks.add('missing use-by' if bb or est else 'unknown date · missing use-by')
    elif not (ub or bb or est):
        if name in PANTRY or name in NAMES.values() or name == 'green beans':
            if name not in SALT:
                advice.append(f'#{b.id} · no date recorded')
        else:
            risks.add('unknown date')
    if review and review <= when:
        risks.add('review due')
    if bb and bb < when:
        if review and review > when:
            advice.append(f'#{b.id} · review on {review:%d %b}')
        elif name in SPICES | SALT:
            advice.append(f'#{b.id} · past best-before')
        else:
            risks.add('past best-before')
    if est and est < when:
        risks.add('past estimate')
