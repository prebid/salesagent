"""Teach pinned Mypy the two real attrs wrappers in pinned referencing.

referencing._attrs delegates directly to attrs.define/frozen. Its legacy
stub hides constructor aliases and frozen fields; use Mypy's native attrs
transform for those exact wrappers instead of suppressing their contracts.
"""

from mypy.plugin import Plugin
from mypy.plugins.attrs import attr_define_makers, attr_frozen_makers


def plugin(version: str) -> type[Plugin]:
    attr_define_makers.add("referencing._attrs.define")
    attr_frozen_makers.add("referencing._attrs.frozen")
    return Plugin
