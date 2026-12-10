"""Keep factory_boy's model parameter through ORM factory inheritance.

SQLAlchemyModelFactory inherits the bare Factory base. This abstract sibling
preserves Factory[T] for its existing create/build methods without replacing a
strategy, declaration, model hook or SQLAlchemy option.
"""

from typing import TypeVar

import factory

T = TypeVar("T")


class TypedFactory(factory.Factory[T]):
    class Meta:
        abstract = True
