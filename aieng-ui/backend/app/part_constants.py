"""Which named part does each constant of a build123d script dimension?"""
from __future__ import annotations

import ast
from collections.abc import Iterable


def _base_name(node: ast.expr) -> str | None:
    """``p`` for ``p``, ``p.part`` and ``p.edges()[0]``."""
    while isinstance(node, (ast.Attribute, ast.Subscript, ast.Call)):
        node = node.func if isinstance(node, ast.Call) else node.value
    return node.id if isinstance(node, ast.Name) else None


def _label_argument(node: ast.AST) -> str | None:
    """``"boss"`` for ``boss(20, 10, label="boss")``."""
    if isinstance(node, ast.Call):
        for keyword in node.keywords:
            if keyword.arg == "label" and isinstance(keyword.value, ast.Constant):
                return str(keyword.value.value or "") or None
    return None


def _target_names(target: ast.expr) -> list[str]:
    if isinstance(target, (ast.Tuple, ast.List)):
        return [name for item in target.elts for name in _target_names(item)]
    name = _base_name(target)
    return [name] if name else []


class _PartConstants(ast.NodeVisitor):
    """Follows constants through assignments, in statement order, into labelled parts.

    A reference to another labelled part is not followed: placing a cover on a
    housing does not make the housing's dimensions the cover's.
    """

    def __init__(self, tree: ast.Module, names: set[str]) -> None:
        self.names = names
        self.used: dict[str, set[str]] = {}  # variable -> constants behind it
        self.labels: dict[str, set[str]] = {}  # variable -> labels it carries now
        self.found: dict[str, set[str]] = {}  # constant -> labels
        self.context: list[set[str]] = []  # constants of the enclosing loops and conditions
        self.labelled: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Attribute) and target.attr == "label":
                        self.labelled.update(_target_names(target))
                    elif _label_argument(node.value):
                        self.labelled.update(_target_names(target))

    def read(self, node: ast.AST, own: Iterable[str] = ()) -> set[str]:
        constants: set[str] = set()
        if isinstance(node, ast.Name):
            if node.id in self.names:
                constants.add(node.id)
            if node.id in own or node.id not in self.labelled:
                constants |= self.used.get(node.id, set())
        for child in ast.iter_child_nodes(node):
            if not _label_argument(child):  # a labelled call is a part of its own
                constants |= self.read(child, own)
        return constants

    def bind(self, label: str, constants: set[str]) -> None:
        for constant in constants:
            self.found.setdefault(constant, set()).add(label)

    def add(self, name: str, constants: set[str]) -> None:
        self.used[name] = self.used.get(name, set()) | constants
        for label in self.labels.get(name, ()):
            self.bind(label, constants)

    def visit_Assign(self, node: ast.Assign) -> None:
        self.assign(node.targets, node.value)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value:
            self.assign([node.target], node.value)

    def assign(self, targets: list[ast.expr], value: ast.expr) -> None:
        self.visit(value)
        for target in targets:
            if isinstance(target, ast.Attribute) and target.attr == "label":
                name = _base_name(target)
                if name and isinstance(value, ast.Constant) and value.value:
                    self.labels.setdefault(name, set()).add(str(value.value))
                    self.bind(str(value.value), self.used.get(name, set()))
                continue
            names = _target_names(target)
            constants = self.read(value, names).union(*self.context)
            continues = self.context or not isinstance(target, (ast.Name, ast.Tuple, ast.List)) or any(
                isinstance(part, ast.Name) and part.id in names for part in ast.walk(value))
            for name in names:
                if not continues:  # the variable now holds something else
                    self.used.pop(name, None)
                    self.labels.pop(name, None)
                if label := _label_argument(value):
                    self.labels.setdefault(name, set()).add(label)
                self.add(name, constants)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self.visit(node.value)
        for name in _target_names(node.target):
            self.add(name, self.read(node.value, [name]).union(*self.context))

    def visit_Call(self, node: ast.Call) -> None:
        self.generic_visit(node)
        if label := _label_argument(node):
            self.bind(label, self.read(node).union(*self.context))

    def visit_Expr(self, node: ast.Expr) -> None:
        self.visit(node.value)
        # `cutters.append(Cylinder(HOLE_D / 2, 9))`
        if isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Attribute):
            if (name := _base_name(node.value.func)) in self.used:
                self.add(name, self.read(node.value, [name]).union(*self.context))

    def nested(self, node: ast.AST, constants: set[str]) -> None:
        self.context.append(constants)
        self.generic_visit(node)
        self.context.pop()

    def visit_For(self, node: ast.For) -> None:
        constants = self.read(node.iter)
        for name in _target_names(node.target):
            self.add(name, constants)
        self.nested(node, constants)

    def visit_If(self, node: ast.If) -> None:
        self.nested(node, self.read(node.test))

    def visit_While(self, node: ast.While) -> None:
        self.nested(node, self.read(node.test))

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        outside = dict(self.used), dict(self.labels), self.context
        self.context = []
        self.generic_visit(node)
        self.used, self.labels, self.context = outside
        self.add(node.name, self.read(node))

    def visit_With(self, node: ast.With) -> None:
        for statement in node.body:
            self.visit(statement)
        # Everything inside `with BuildPart() as bp:` builds bp.
        for item in node.items:
            if item.optional_vars is not None:
                for name in _target_names(item.optional_vars):
                    if not self.context:  # a second `as bp` starts another part
                        self.used.pop(name, None)
                        self.labels.pop(name, None)
                    self.add(name, self.read(node, [name]).union(*self.context))


def constants_by_part(source_code: str, constant_names: Iterable[str] | None) -> dict[str, set[str]]:
    """Labels of the parts each constant dimensions; a constant that reaches none is absent."""
    names = {str(name) for name in constant_names or ()}
    try:
        tree = ast.parse(source_code)
    except (SyntaxError, ValueError):
        return {}
    visitor = _PartConstants(tree, names)
    visitor.visit(tree)
    return visitor.found
