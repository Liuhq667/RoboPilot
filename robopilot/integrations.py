from importlib.util import find_spec


if find_spec(__package__ + ".h10") is not None:
    from .h10 import ADAPTER

    BUILTINS = (ADAPTER,)
else:
    BUILTINS = ()
