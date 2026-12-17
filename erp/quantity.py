"""Unit-aware scalar and array quantities for HomERP."""
from dataclasses import dataclass
from typing import Any, Sequence
from numbers import Real

import numpy as np
from pint import UnitRegistry

ureg = UnitRegistry()
Q_ = ureg.Quantity
ureg.define('item = [item] = items')
ureg.define('portion = [portion] = portions')
ureg.define('au_tsp = 5 * milliliter')
ureg.define('au_tbsp = 20 * milliliter')
ureg.define('au_cup = 250 * milliliter')

# Bare cooking units use Pint's defaults; specify au_* for Australian recipes.

@dataclass(frozen=True, eq=False)
class Quantity:
    q: Any
    __array_priority__ = 1000

    @classmethod
    def from_value(cls, value, unit: str):
        if isinstance(value, (list, tuple)):
            value = np.asarray(value)
        return cls(Q_(value, kitchen_unit(unit)))

    def __call__(self, unit: str) -> str:
        return fmt(self, unit=unit, fmt_mag='{:g}')

    def si(self):
        return Quantity(self.q.to_base_units())

    @property
    def magnitude(self):
        return self.q.magnitude

    @property
    def units(self):
        return self.q.units

    @property
    def dim(self):
        return str(self.q.dimensionality)

    def to(self, unit: str):
        return Quantity(self.q.to(kitchen_unit(unit)))

    def __add__(self, other):
        if not isinstance(other, Quantity):
            return NotImplemented
        return Quantity(self.q + other.q)

    def __sub__(self, other):
        if not isinstance(other, Quantity):
            return NotImplemented
        return Quantity(self.q - other.q)

    def __mul__(self, other):
        if isinstance(other, Quantity):
            return Quantity(self.q * other.q)
        if isinstance(other, (Real, np.number, np.ndarray)):
            return Quantity(self.q * other)
        return NotImplemented

    __rmul__ = __mul__

    def __truediv__(self, other):
        if isinstance(other, Quantity):
            return Quantity(self.q / other.q)
        if isinstance(other, (Real, np.number, np.ndarray)):
            return Quantity(self.q / other)
        return NotImplemented

    def __rtruediv__(self, other):
        if isinstance(other, (Real, np.number, np.ndarray)):
            return Quantity(other / self.q)
        return NotImplemented

    def __pow__(self, other):
        if isinstance(other, Quantity):
            other = other.to('dimensionless').magnitude
        if isinstance(other, (Real, np.number)):
            return Quantity(self.q ** other)
        return NotImplemented

    def __getitem__(self, item):
        if np.ndim(self.magnitude) == 0:
            raise TypeError('Scalar quantity cannot be indexed')
        return Quantity(self.q[item])

    def __len__(self):
        return 1 if np.ndim(self.magnitude) == 0 else len(self.magnitude)

    def _reduce(self, operation, axis=None):
        if np.ndim(self.magnitude) == 0 and axis is None:
            return self
        result = operation(np.asarray(self.magnitude), axis=axis)
        return Quantity.from_value(result, str(self.units))

    def sum(self, axis=None):
        return self._reduce(np.sum, axis)

    def min(self, axis=None):
        return self._reduce(np.min, axis)

    def max(self, axis=None):
        return self._reduce(np.max, axis)

    def mean(self, axis=None):
        return self._reduce(np.mean, axis)

    def __lt__(self, other):
        if not isinstance(other, Quantity):
            return NotImplemented
        return self.q < other.q

    def __le__(self, other):
        if not isinstance(other, Quantity):
            return NotImplemented
        return self.q <= other.q

    def __gt__(self, other):
        if not isinstance(other, Quantity):
            return NotImplemented
        return self.q > other.q

    def __ge__(self, other):
        if not isinstance(other, Quantity):
            return NotImplemented
        return self.q >= other.q

    def __eq__(self, other):
        if not isinstance(other, Quantity):
            return NotImplemented
        return self.q == other.q

    __hash__ = None


def kitchen_unit(unit):
    if not isinstance(unit, str):
        return unit
    key = unit.strip().lower()
    return key if key in {'g','kg','mg','ml','l','item','items','portion','portions',
                          'au_tsp','au_tbsp','au_cup','tsp','tbsp','cup','cups','oz','lb',
                          'grams','gram','millilitres','litres'} else unit.strip()


def Q(value, unit: str) -> Quantity:
    """Construct a quantity or convert an existing one to the requested unit."""
    if isinstance(value, Quantity):
        return value.to(unit)
    return Quantity.from_value(value, unit)


def assert_same_dimension(a: Quantity, b: Quantity, msg=None):
    if a.q.dimensionality != b.q.dimensionality:
        raise ValueError(msg or f'Incompatible dimensions: {a.dim} vs {b.dim}')


DISPLAY_PROFILES = {
    'si': {'[mass]': 'kg', '[length] ** 3': 'm^3'},
    'metric': {'[mass]': 'g', '[length] ** 3': 'ml',
               '[item]': 'item', '[portion]': 'portion'},
    'mass_preferred': {'[mass]': 'g', '[length] ** 3': 'ml',
                       '[item]': 'item', '[portion]': 'portion'},
    'imperial': {'[mass]': 'oz', '[length] ** 3': 'fl_oz',
                 '[item]': 'item', '[portion]': 'portion'},
}


def fmt(q: Quantity, profile='metric', unit=None, fmt_mag='{:.3g}') -> str:
    if unit is None:
        unit = DISPLAY_PROFILES[profile].get(q.dim, str(q.units))
    converted = q.to(unit)
    mag = converted.magnitude
    if np.ndim(mag) == 0:
        rendered = fmt_mag.format(mag)
    else:
        rendered = np.array2string(np.asarray(mag),
                                   formatter={'all': fmt_mag.format})
    return f'{rendered} {converted.units}'


def all_identical(lst):
    return len(set(lst)) == 1


def extract_values(vals: Sequence[Quantity], mag_only=False, preferred_unit=None):
    if len(vals) == 0 and preferred_unit is None:
        raise ValueError('Empty sequence requires an explicit preferred_unit')
    unit = preferred_unit if preferred_unit is not None else str(vals[0].units)
    values = np.asarray([val.to(unit).magnitude for val in vals])
    return values if mag_only else Q(values, unit)


def nearest_quantity(options: Quantity, target: Quantity) -> tuple:
    """Find nearest element in a non-empty 1-D array; first wins ties."""
    values = np.asarray(options.to(str(target.units)).magnitude)
    if values.ndim != 1 or values.size == 0 or np.ndim(target.magnitude) != 0:
        raise ValueError('Expected non-empty 1-D options and a scalar target')
    t = target.magnitude
    if not np.all(np.isfinite(values)) or not np.isfinite(t):
        raise ValueError('Options and target must be finite')
    warning = int(t > values.max()) - int(t < values.min())
    message = ''
    if warning:
        limit = values.max() if warning > 0 else values.min()
        relation = 'exceeds maximum' if warning > 0 else 'is below minimum'
        message = f'Target {t:g} {target.units} {relation} {limit:g} {target.units}'
    idx = int(np.argmin(np.abs(values - t)))
    return options[idx], {'warning': warning, 'warning_msg': message, 'idx': idx}
