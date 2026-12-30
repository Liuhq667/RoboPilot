import ast
from dataclasses import dataclass, field
from collections import defaultdict

from .rl_signals import package_signals


@dataclass(frozen=True, slots=True)
class Member:
    owner: object
    name: str


@dataclass(frozen=True, slots=True)
class Call:
    site: tuple
    function: object
    args: tuple
    keywords: tuple


def reference(node, depth=0):
    if depth > 12:
        return None
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return Member(reference(node.value, depth + 1), node.attr)
    if isinstance(node, ast.Call):
        if len(node.args) + len(node.keywords) > 64 or any(k.arg is None for k in node.keywords):
            return None
        if any(isinstance(arg, ast.Starred) for arg in node.args):
            return None
        return Call((node.lineno, node.col_offset), reference(node.func, depth + 1),
                    tuple(reference(arg, depth + 1) for arg in node.args),
                    tuple((k.arg, reference(k.value, depth + 1)) for k in node.keywords))


@dataclass(slots=True)
class Flow:
    params: tuple = ()
    positional: int = 0
    posonly: int = 0
    defaults: dict = field(default_factory=dict)
    varargs: bool = False
    kwargs: bool = False
    bases: tuple | None = None
    imports: dict = field(default_factory=dict)
    actions: list = field(default_factory=list)

    def bind(self, args, named):
        if len(args) > self.positional and not self.varargs:
            return None
        bound = dict(zip(self.params[:self.positional], args))
        for name, value in named.items():
            if name not in self.params[self.posonly:]:
                if self.kwargs:
                    continue
                return None
            if name in bound:
                return None
            bound[name] = value
        if any(name not in bound and name not in self.defaults for name in self.params):
            return None
        return bound

    def record(self, node):
        if isinstance(node, ast.ClassDef):
            self.bases = tuple(reference(base) for base in node.bases)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            positions = args.posonlyargs + args.args
            self.params = tuple(a.arg for a in positions + args.kwonlyargs)
            self.positional, self.posonly = len(positions), len(args.posonlyargs)
            self.varargs, self.kwargs = args.vararg is not None, args.kwarg is not None
            defaults = [None] * (self.positional - len(args.defaults)) + args.defaults + args.kw_defaults
            for key, expr in zip(self.params, defaults):
                if expr is not None:
                    self.defaults[key] = reference(expr) if isinstance(expr, (ast.Name, ast.Attribute)) else None
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            value = reference(node.value)
            for target in targets:
                if isinstance(target, (ast.Name, ast.Attribute)):
                    self.actions.append((reference(target), value))
        elif isinstance(node, ast.Return):
            self.actions.append(("@return", reference(node.value)))
        elif isinstance(node, ast.Call):
            if call := reference(node):
                self.actions.append((None, call))


@dataclass(frozen=True, slots=True)
class Symbol:
    path: str
    name: str


@dataclass(slots=True)
class Instance:
    symbol: Symbol
    fields: dict = field(default_factory=dict)


@dataclass(slots=True)
class Method:
    owner: Instance
    function: Symbol


class Resolver:
    def __init__(self, parsed, check):
        self.parsed = parsed
        self.check = check
        self.active = set()
        self.visited = set()
        self.globals = {}
        self.signals = defaultdict(set)
        self.links = defaultdict(set)
        self.remaining = 150_000
        self.limited = False

    def _flow(self, symbol):
        block = self.parsed.get(symbol.path, {}).get(symbol.name)
        return block.flow if block else None

    def _lookup(self, here, name, local):
        if name in local:
            return local[name]
        if here.name:
            nested = Symbol(here.path, here.name + "." + name)
            if self._flow(nested):
                return nested
        return self.globals.get(here.path, {}).get(name, Symbol(here.path, name))

    def _export(self, symbol):
        for _ in range(24):
            if not isinstance(symbol, Symbol) or not symbol.path or not symbol.name:
                return symbol
            flow = self._flow(Symbol(symbol.path, ""))
            if not flow or symbol.name not in flow.imports:
                return symbol
            symbol = self.globals.get(symbol.path, flow.imports).get(symbol.name)
        self.limited = True

    def _method(self, symbol, name, seen):
        if symbol in seen or len(seen) >= 24:
            return
        seen.add(symbol)
        method = Symbol(symbol.path, symbol.name + "." + name)
        if self._flow(method):
            return method
        flow = self._flow(symbol)
        if flow and flow.bases:
            for base in flow.bases:
                if not (isinstance(base, str) or isinstance(base, Member) and isinstance(base.owner, str)):
                    continue
                parent = self._value(symbol, base, {}, {})
                if isinstance(parent, Symbol) and parent.path:
                    if inherited := self._method(parent, name, seen):
                        return inherited

    def _value(self, here, expression, local, memo):
        if isinstance(expression, str):
            return self._export(self._lookup(here, expression, local))
        if isinstance(expression, Member):
            owner = self._value(here, expression.owner, local, memo)
            if isinstance(owner, Instance):
                if expression.name in owner.fields:
                    return owner.fields[expression.name]
                if method := self._method(owner.symbol, expression.name, set()):
                    return Method(owner, method)
            if isinstance(owner, Symbol):
                return self._export(Symbol(owner.path, ".".join(filter(None, (owner.name, expression.name)))))
        if isinstance(expression, Call):
            if expression.site not in memo:
                target = self._value(here, expression.function, local, memo)
                args = [self._value(here, arg, local, memo) for arg in expression.args]
                named = {k: self._value(here, v, local, memo) for k, v in expression.keywords}
                memo[expression.site] = self._invoke(here, target, expression.site[0], args, named)
            return memo[expression.site]

    def _invoke(self, here, target, line, args, named):
        if isinstance(target, Method):
            args = [target.owner, *args]
            target = target.function
        if not isinstance(target, Symbol):
            return
        if not target.path:
            self.signals[here].update(package_signals(target.name, line, "call"))
            return
        flow = self._flow(target)
        if not flow:
            return
        self.links[here].add(target)
        if flow.bases is not None:
            instance = Instance(target)
            if init := self._method(target, "__init__", set()):
                self.links[target].add(init)
                self._run(init, [instance, *args], named)
            return instance
        return self._run(target, args, named)

    def _run(self, here, args, named):
        if here in self.active:
            return
        flow = self._flow(here)
        if not flow:
            return
        if len(self.active) >= 32 or self.remaining <= 0:
            self.limited = True
            return
        if here.name and here.path not in self.globals:
            self._run(Symbol(here.path, ""), [], {})
        self.visited.add(here)
        self.active.add(here)
        local = dict(flow.imports)
        if not here.name:
            self.globals[here.path] = local
        bound = flow.bind(args, named)
        for key in flow.params:
            if bound is None:
                local[key] = None
            elif key in bound:
                local[key] = bound[key]
            else:
                local[key] = self._value(Symbol(here.path, ""), flow.defaults[key], {}, {})
        memo, returned = {}, []
        try:
            for dest, expr in flow.actions:
                self.remaining -= 1
                if self.remaining < 0:
                    self.limited = True
                    break
                if self.remaining % 256 == 0:
                    self.check()
                value = self._value(here, expr, local, memo)
                if dest == "@return":
                    returned.append(value)
                elif isinstance(dest, str):
                    local[dest] = value
                elif isinstance(dest, Member):
                    owner = self._value(here, dest.owner, local, memo)
                    if isinstance(owner, Instance):
                        owner.fields[dest.name] = value
        finally:
            self.active.remove(here)
        if len(returned) == 1:
            return returned[0]

    def follow(self, path, scope):
        here = Symbol(path, scope)
        if here not in self.visited:
            self._run(here, [], {})
        return [(item.path, item.name) for item in self.links.get(here, ())]
