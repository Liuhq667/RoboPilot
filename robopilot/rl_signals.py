import ast
from dataclasses import dataclass


PACKAGES = {
    "stable_baselines3": ("framework", "Stable-Baselines3"),
    "sb3_contrib": ("framework", "SB3 Contrib"),
    "ray.rllib": ("framework", "RLlib"),
    "rsl_rl": ("framework", "RSL-RL"),
    "skrl": ("framework", "skrl"),
    "tianshou": ("framework", "Tianshou"),
    "cleanrl": ("framework", "CleanRL"),
    "torchrl": ("framework", "TorchRL"),
    "tf_agents": ("framework", "TF-Agents"),
    "acme": ("framework", "Acme"),
    "gymnasium": ("simulator", "Gymnasium"),
    "gym": ("simulator", "Gym"),
    "mujoco": ("simulator", "MuJoCo"),
    "mujoco_py": ("simulator", "MuJoCo"),
    "isaaclab": ("simulator", "Isaac Lab"),
    "omni.isaac.lab": ("simulator", "Isaac Lab"),
    "isaacgym": ("simulator", "Isaac Gym"),
    "pybullet": ("simulator", "PyBullet"),
    "dm_control": ("simulator", "DeepMind Control"),
    "brax": ("simulator", "Brax"),
    "numpy": ("backend", "NumPy"),
    "scipy": ("backend", "SciPy"),
    "torch": ("backend", "PyTorch"),
    "tensorflow": ("backend", "TensorFlow"),
    "jax": ("backend", "JAX"),
}
ALGORITHMS = {
    name + suffix: name
    for name in ("PPO", "SAC", "A2C", "A3C", "ARS", "CEM", "DQN", "DDPG", "TD3", "TRPO",
                 "IMPALA", "MAPPO", "IPPO", "RecurrentPPO", "MaskablePPO", "QRDQN", "TQC")
    for suffix in ("", "Config", "Trainer", "Policy", "Agent", "Loss")
}
DIRECT = {"scipy.optimize.differential_evolution": "差分进化", "control.lqr": "LQR",
          "control.dlqr": "LQR", "control.matlab.lqr": "LQR", "control.matlab.dlqr": "LQR"}


@dataclass(frozen=True)
class Signal:
    category: str
    label: str
    line: int
    strength: str


def _names(node):
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def _method(fn):
    if isinstance(fn, ast.Attribute):
        return fn.attr
    return fn.id if isinstance(fn, ast.Name) else ""


def _symmetric(values):
    if not isinstance(values, (ast.Tuple, ast.List)) or len(values.elts) != 2:
        return False
    a, b = values.elts
    if isinstance(a, ast.UnaryOp) and isinstance(a.op, ast.USub):
        a, b = b, a
    if isinstance(a, ast.UnaryOp) and isinstance(a.op, ast.UAdd):
        a = a.operand
    return (isinstance(a, ast.Constant) and a.value == 1 and isinstance(b, ast.UnaryOp)
            and isinstance(b.op, ast.USub) and isinstance(b.operand, ast.Constant) and b.operand.value == 1)


def _search(assignments, signs, methods):
    if not methods & {"normal", "randn", "standard_normal"}:
        return
    draws, ranked, elites, differences, gradients = set(), set(), set(), set(), set()
    plus, minus, stats = set(), set(), set()
    for node in assignments:
        value = node.value
        if not value:
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        output = {t.id for t in targets if isinstance(t, ast.Name)}
        if not output:
            continue
        inputs = _names(value)
        calls = {_method(n.func) for n in ast.walk(value) if isinstance(n, ast.Call)}
        if calls & {"normal", "randn", "standard_normal"}:
            draws.update(output)
        if calls & {"argsort", "argpartition", "topk"}:
            ranked.update(output)
        if isinstance(value, ast.Subscript) and _names(value.value) & draws and _names(value.slice) & ranked:
            elites.update(output)
        if inputs & elites:
            stats.update(calls & {"mean", "std", "var"})
            if "mean" in stats and stats & {"std", "var"}:
                yield Signal("algorithm", "CEM", node.lineno, "pattern")
                return
        if not draws:
            continue
        for expr in ast.walk(value):
            if not isinstance(expr, ast.BinOp) or not isinstance(expr.op, (ast.Add, ast.Sub)):
                continue
            left, right = _names(expr.left), _names(expr.right)
            for sample in right & draws:
                for center in left - draws:
                    (plus if isinstance(expr.op, ast.Add) else minus).add((center, sample))
                    if right & signs:
                        minus.add((center, sample))
            if isinstance(expr.op, ast.Sub) and left and right and not right & draws:
                differences.update(output)
        for center, sample in plus & minus:
            combined = sample in inputs and bool(inputs & differences)
            if center in output and (isinstance(node, ast.AugAssign) or center in inputs):
                if (combined or inputs & gradients) and (ranked or "std" in methods):
                    yield Signal("algorithm", "ARS", node.lineno, "pattern")
                    return
            if combined:
                gradients.update(output)


def _surrogate(assignments, minima):
    if not minima:
        return
    values = {node.targets[0].id: node.value for node in assignments
              if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)}

    def resolve(node):
        return values.get(node.id, node) if isinstance(node, ast.Name) else node

    def operand(call):
        if isinstance(call.func, ast.Attribute) and not isinstance(call.func.value, ast.Name):
            return call.func.value
        return call.args[0] if call.args else getattr(call.func, "value", None)

    for call in minima:
        if len(call.args) != 2:
            continue
        left, right = map(resolve, call.args)
        if not all(isinstance(n, ast.BinOp) and isinstance(n.op, ast.Mult) for n in (left, right)):
            continue
        for first, second in ((left, right), (right, left)):
            for ratio, advantage in ((first.left, first.right), (first.right, first.left)):
                if not isinstance(ratio, ast.Name) or not isinstance(advantage, ast.Name):
                    continue
                exp = resolve(ratio)
                if not isinstance(exp, ast.Call) or _method(exp.func) != "exp":
                    continue
                difference = resolve(operand(exp))
                if not isinstance(difference, ast.BinOp) or not isinstance(difference.op, ast.Sub):
                    continue
                for term, weight in ((second.left, second.right), (second.right, second.left)):
                    clip = resolve(term)
                    if (isinstance(weight, ast.Name) and weight.id == advantage.id
                            and isinstance(clip, ast.Call) and _method(clip.func) in ("clip", "clamp")
                            and ratio.id in _names(clip)):
                        return Signal("algorithm", "PPO", call.lineno, "pattern")


def package_signals(name, line, strength):
    pieces = name.split(".")
    for length in (3, 2, 1):
        if package := PACKAGES.get(".".join(pieces[:length])):
            yield Signal(*package, line, strength)
            if package[0] == "framework" and pieces[-1] in ALGORITHMS:
                yield Signal("algorithm", ALGORITHMS[pieces[-1]], line, strength)
            break
    if name in DIRECT:
        yield Signal("algorithm", DIRECT[name], line, strength)


class _Visitor(ast.NodeVisitor):
    def __init__(self, local=()):
        self.local = local
        self.bindings = {}
        self.signals = {}

    def emit(self, category, label, line, strength):
        self.signals.setdefault((category, label, strength, line), Signal(category, label, line, strength))

    def record(self, name, line, strength):
        if name.partition(".")[0] not in self.local:
            for signal in package_signals(name, line, strength):
                self.emit(signal.category, signal.label, line, strength)

    def resolve(self, node):
        names = []
        while isinstance(node, ast.Attribute):
            names.append(node.attr)
            node = node.value
        origin = self.bindings.get(node.id) if isinstance(node, ast.Name) else None
        return ".".join([origin, *reversed(names)]) if origin else ""

    def visit_Import(self, node):
        for alias in node.names:
            root = alias.name.split(".")[0]
            self.bindings[alias.asname or root] = alias.name if alias.asname else root
            self.record(alias.name, node.lineno, "import")

    def visit_ImportFrom(self, node):
        for alias in node.names:
            name = "" if node.level else f"{node.module}.{alias.name}"
            self.bindings[alias.asname or alias.name] = name
            if name:
                self.record(name, node.lineno, "import")

    def visit_Call(self, node):
        if _method(node.func) in ("min", "minimum"):
            self.minima.append(node)
        name = self.resolve(node.func)
        if name:
            self.record(name, node.lineno, "call")
            self.calls.setdefault(name, node.lineno)
        self.methods.add(_method(node.func))
        self.generic_visit(node)

    def visit_For(self, node):
        if isinstance(node.target, ast.Name) and _symmetric(node.iter):
            self.signs.add(node.target.id)
        self.generic_visit(node)

    def visit_Assign(self, node):
        self.generic_visit(node)
        self.assignments.append(node)
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            if isinstance(target, ast.Name):
                self.bindings[target.id] = self.resolve(node.value)

    visit_AnnAssign = visit_AugAssign = visit_Assign

    def scope(self, node):
        self.minima = []
        self.calls, self.methods, self.assignments, self.signs = {}, set(), [], set()
        self.generic_visit(node)
        if surrogate := _surrogate(self.assignments, self.minima):
            self.emit(surrogate.category, surrogate.label, surrogate.line, surrogate.strength)
        for name in ("scipy.linalg.solve_discrete_are", "scipy.linalg.solve_continuous_are"):
            if name in self.calls and self.calls.keys() & {"numpy.linalg.solve", "numpy.linalg.inv", "scipy.linalg.solve"}:
                self.emit("algorithm", "LQR", self.calls[name], "pattern")
        for signal in _search(self.assignments, self.signs, self.methods):
            self.emit(signal.category, signal.label, signal.line, signal.strength)

    def visit_FunctionDef(self, node):
        self.bindings.pop(node.name, None)
        child = _Visitor(self.local)
        child.signals = self.signals
        child.bindings = self.bindings.copy()
        if not isinstance(node, ast.ClassDef):
            for arg in ast.walk(node.args):
                if isinstance(arg, ast.arg):
                    child.bindings.pop(arg.arg, None)
        child.scope(node)

    visit_AsyncFunctionDef = visit_ClassDef = visit_FunctionDef


def analyze(tree: ast.Module, local=()) -> list[Signal]:
    visitor = _Visitor(local)
    visitor.scope(tree)
    return sorted(visitor.signals.values(), key=lambda item: (item.line, item.category, item.label))
