# Copyright (c) 2025-2026 McIndi Solutions, LLC
# This file is part of the Delve project, which is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the root of this repository for details.

import logging
import ast
import re

from django.db.models import F, Value, Q, Func, ExpressionWrapper
from django.db.models.fields.json import KT
from django.db.models import (
    DurationField,
    CharField,
    TextField,
    IntegerField,
    FloatField,
    BooleanField,
    DateField,
    DateTimeField,
    TimeField,
    DecimalField,
)
from django.db.models import (
    Sum,
    Avg,
    Count,
    Max,
    Min,
    StdDev,
    Variance,
)
from django.db.models.functions import (
    Lower,
    Upper,
    Length,
    Trim,
    Cast,
    Coalesce,
    Concat,
    Greatest,
    JSONObject,
    Least,
    LPad,
    RPad,
    LTrim,
    RTrim,
    Substr,
    Replace,
    Reverse,
    Now,
    TruncDate,
    TruncMonth,
    TruncYear,
    StrIndex,
    Abs,
    # Acos,
    # Asin,
    # Atan,
    ATan2,
    Ceil,
    Cos,
    Cot,
    Degrees,
    Exp,
    Floor,
    Ln,
    Log,
    # Log10,
    Mod,
    Pi,
    Power,
    Radians,
    Round,
    Sign,
    Sin,
    Sqrt,
    Tan,
    Trunc,
    Extract,
    ExtractDay,
    ExtractHour,
    ExtractMinute,
    ExtractMonth,
    ExtractQuarter,
    ExtractSecond,
    ExtractWeek,
    ExtractWeekDay,
    ExtractYear,
)

from events.util import cast

SUPPORTED_FUNCTIONS = {
    'ExpressionWrapper': ExpressionWrapper,
    'Lower': Lower,
    'Upper': Upper,
    'Length': Length,
    'Trim': Trim,
    'Cast': Cast,
    'Coalesce': Coalesce,
    'Concat': Concat,
    'Greatest': Greatest,
    'JSONObject': JSONObject,
    'Least': Least,
    'LPad': LPad,
    'RPad': RPad,
    'LTrim': LTrim,
    'RTrim': RTrim,
    'Substr': Substr,
    'Replace': Replace,
    'Reverse': Reverse,
    'Value': Value,
    'F': F,
    'Q': Q,
    'Now': Now,
    'TruncDate': TruncDate,
    'TruncMonth': TruncMonth,
    'TruncYear': TruncYear,
    'StrIndex': StrIndex,
    'Abs': Abs,
    # 'Acos': Acos,
    # 'Asin': Asin,
    # 'Atan': Atan,
    'ATan2': ATan2,
    'Ceil': Ceil,
    'Cos': Cos,
    'Cot': Cot,
    'Degrees': Degrees,
    'Exp': Exp,
    'Floor': Floor,
    'KT': KT,
    'Ln': Ln,
    'Log': Log,
    # 'Log10': Log10,
    'Mod': Mod,
    'Pi': Pi,
    'Power': Power,
    'Radians': Radians,
    'Round': Round,
    'Sign': Sign,
    'Sin': Sin,
    'Sqrt': Sqrt,
    'Tan': Tan,
    'Trunc': Trunc,
    'Extract': Extract,
    'ExtractDay': ExtractDay,
    'ExtractHour': ExtractHour,
    'ExtractMinute': ExtractMinute,
    'ExtractMonth': ExtractMonth,
    'ExtractQuarter': ExtractQuarter,
    'ExtractSecond': ExtractSecond,
    'ExtractWeek': ExtractWeek,
    'ExtractWeekDay': ExtractWeekDay,
    'ExtractYear': ExtractYear,
}

AGGREGATION_FUNCTIONS = {
    'Sum': Sum,
    'Avg': Avg,
    'Count': Count,
    'Max': Max,
    'Min': Min,
    'StdDev': StdDev,
    'Variance': Variance,
}

FIELD_CLASSES = {
    'CharField': CharField,
    'TextField': TextField,
    'IntegerField': IntegerField,
    'FloatField': FloatField,
    'BooleanField': BooleanField,
    'DateField': DateField,
    'DateTimeField': DateTimeField,
    'TimeField': TimeField,
    'DecimalField': DecimalField,
    'DurationField': DurationField,
}

class QuotedStr(str):
    """A string written in quotes. A bare name is a plain ``str``."""


MAX_DEPTH = 12
MAX_NODES = 200
_IDENT = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_PATH_SEGMENT = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
# Options a function may take. SQL fragments (template, function, arg_joiner)
# and private options are never accepted.
ALLOWED_OPTIONS = {"output_field", "default", "distinct", "filter", "tzinfo"}
# Positional arguments that are fixed words, not expressions.
KEYWORD_ARGS = {
    "Trunc": {1: {"year", "quarter", "month", "week", "day", "hour", "minute", "second", "date", "time"}},
    "Extract": {1: {"year", "quarter", "month", "week", "day", "hour", "minute", "second",
                    "week_day", "iso_week_day", "iso_year"}},
}
# Calls whose string arguments are field paths rather than text values.
PATH_FUNCTIONS = {"F", "KT"}


def validate_field_path(path):
    """Return ``path`` if it is plain field names joined by double underscores."""
    if not isinstance(path, str) or not path or len(path) > 200:
        raise ValueError("Invalid field name")
    parts = path.split("__")
    if len(parts) > 8 or not all(_PATH_SEGMENT.match(part) for part in parts):
        raise ValueError(f"Invalid field name: {path!r}")
    return path


def validate_alias(name):
    if not isinstance(name, str) or not _IDENT.match(name) or "__" in name:
        raise ValueError(f"Invalid name: {name!r}")
    return name


def evaluate_node(node, _state=None, _depth=0):
    """
    Turn an AST node into plain data: names, constants, calls and operators.

    Only a small set of node types is accepted. Anything else is refused.
    """
    if _state is None:
        _state = {"nodes": 0}
    _state["nodes"] += 1
    if _depth > MAX_DEPTH or _state["nodes"] > MAX_NODES:
        raise ValueError("Expression is too complex")
    ev = lambda n: evaluate_node(n, _state, _depth + 1)
    if isinstance(node, list):
        return [ev(n) for n in node]
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise ValueError("Only plain function names can be called")
        func_name = node.func.id
        args = [ev(arg) for arg in node.args]
        kwargs = {}
        for kw in node.keywords:
            if kw.arg is None:
                raise ValueError("Unpacking arguments is not supported")
            kwargs[kw.arg] = ev(kw.value)
        return func_name, args, kwargs
    elif isinstance(node, ast.Assign):
        if len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name):
            raise ValueError("Unsupported assignment")
        return {node.targets[0].id: ev(node.value)}
    elif isinstance(node, ast.Expr):
        return ev(node.value)
    elif isinstance(node, ast.Constant):
        value = node.value
        if isinstance(value, str):
            return QuotedStr(value)
        if value is None or isinstance(value, (bool, int, float)):
            return value
        raise ValueError(f"Unsupported constant: {type(value).__name__}")
    elif isinstance(node, ast.Name):
        return node.id
    elif isinstance(node, ast.Attribute):
        inner = ev(node.value)
        if not isinstance(inner, str) or isinstance(inner, QuotedStr):
            raise ValueError("Unsupported attribute access")
        return f"{inner}__{node.attr}"
    elif isinstance(node, ast.BinOp):
        return ('BinOp', ev(node.left), node.op, ev(node.right))
    elif isinstance(node, ast.UnaryOp):
        return ('UnaryOp', ev(node.operand), node.op)
    else:
        raise ValueError(f"Unsupported AST node type: {type(node).__name__}")

def parse_field_expressions(field_expressions):
    """
    Parse a list of field expressions into AST nodes.

    Args:
        field_expressions: List of field expressions as strings.

    Returns:
        List of parsed expressions.
    """
    parsed_expressions = []
    for expr in field_expressions:
        logging.debug(f"Parsing field expression: {expr}")
        try:
            tree = ast.parse(expr, mode='single')
            parsed_expressions.extend(evaluate_node(tree.body))
        except SyntaxError as e:
            logging.error(f"Syntax error in expression '{expr}': {e}")
            raise
    return parsed_expressions

def parse_function_args(func_name, func_args):
    """
    Parse function arguments into positional and keyword arguments.

    Args:
        func_name: The name of the function.
        func_args: List of function arguments as strings.

    Returns:
        Tuple of positional arguments and keyword arguments.
    """
    args = []
    kwargs = {}
    for arg in func_args:
        if '=' in arg:
            key, value = arg.split('=', 1)
            key = key.strip()
            value = value.strip()
            kwargs[key] = value
        else:
            args.append(arg.strip())
    return args, kwargs

def generate_keyword_args(parsed_expressions, check_paths=True, defines_aliases=False, assignable=()):
    """
    Build Django expressions from parsed data using an allowlist.

    Functions come from SUPPORTED_FUNCTIONS and AGGREGATION_FUNCTIONS only.
    Options come from ALLOWED_OPTIONS. Names must be plain field names. Quoted
    text is always passed as a value, never as SQL.

    Returns:
        Tuple of positional arguments and keyword arguments.
    """
    positional_args = []
    keyword_args = {}
    paths = []  # every field path the expression uses, checked at the end
    aliases = set()
    allowed_calls = set(SUPPORTED_FUNCTIONS) | set(AGGREGATION_FUNCTIONS)
    allowed_calls -= {"Func", "Value"}

    def literal(value):
        """A value from the user: text stays text."""
        if isinstance(value, QuotedStr):
            return str(value)
        if isinstance(value, str):
            return cast(value.strip())
        return value

    def as_expression(expr, func=None, index=None):
        if isinstance(expr, tuple) and expr and expr[0] == 'BinOp':
            _, left, op, right = expr
            l, r = as_expression(left), as_expression(right)
            ops = {
                ast.Add: lambda: l + r, ast.Sub: lambda: l - r,
                ast.Mult: lambda: l * r, ast.Div: lambda: l / r,
                ast.Mod: lambda: l % r, ast.Pow: lambda: l ** r,
                ast.BitOr: lambda: l | r, ast.BitAnd: lambda: l & r,
                ast.BitXor: lambda: l ^ r,
            }
            if type(op) not in ops:
                raise ValueError(f"Unsupported binary operator: {type(op).__name__}")
            return ops[type(op)]()
        if isinstance(expr, tuple) and expr and expr[0] == 'UnaryOp':
            _, operand, op = expr
            inner = as_expression(operand)
            if isinstance(op, ast.USub):
                return -inner
            if isinstance(op, ast.Invert):
                return ~inner
            raise ValueError(f"Unsupported unary operator: {type(op).__name__}")
        if isinstance(expr, tuple):
            return call(*expr)
        if isinstance(expr, QuotedStr):
            words = KEYWORD_ARGS.get(func, {}).get(index)
            if words is not None:
                if str(expr) not in words:
                    raise ValueError(f"Unsupported option {str(expr)!r} for {func}")
                return str(expr)
            return Value(str(expr))
        if isinstance(expr, str):
            if expr in FIELD_CLASSES:
                return FIELD_CLASSES[expr]()
            paths.append(validate_field_path(expr))
            return F(paths[-1])
        if expr is None or isinstance(expr, (bool, int, float)):
            return expr
        raise ValueError("Unsupported expression")

    def call(name, args, kwargs):
        if name not in allowed_calls and name not in {"F"}:
            raise ValueError(f"Function {name} is not supported")
        if name in PATH_FUNCTIONS:
            if kwargs or len(args) != 1 or not isinstance(args[0], str):
                raise ValueError(f"{name} takes one field name")
            paths.append(validate_field_path(str(args[0])))
            return SUPPORTED_FUNCTIONS[name](paths[-1])
        if name == "Q":
            if args:
                raise ValueError("Q takes keyword lookups only")
            for k in kwargs:
                paths.append(validate_field_path(k))
            return Q(**{k: literal(v) for k, v in kwargs.items()})
        converted_args = [as_expression(a, name, i) for i, a in enumerate(args)]
        converted_kwargs = {}
        for key, value in kwargs.items():
            if name == "JSONObject":
                converted_kwargs[validate_alias(key)] = as_expression(value)
            elif key in ALLOWED_OPTIONS:
                if key == "tzinfo":
                    converted_kwargs[key] = literal(value)
                elif key in ("distinct",):
                    if not isinstance(value, bool):
                        raise ValueError("distinct must be True or False")
                    converted_kwargs[key] = value
                elif key == "default":
                    converted_kwargs[key] = as_expression(value)
                else:
                    converted_kwargs[key] = as_expression(value)
            else:
                raise ValueError(f"Option {key!r} is not supported")
        func_class = SUPPORTED_FUNCTIONS.get(name) or AGGREGATION_FUNCTIONS.get(name)
        return func_class(*converted_args, **converted_kwargs)

    for expr in parsed_expressions:
        if isinstance(expr, dict):
            for key, value in expr.items():
                if isinstance(value, tuple):
                    keyword_args[validate_alias(key)] = as_expression(value)
                    aliases.add(key)
                    if check_paths and defines_aliases:
                        from events.search_commands.util import check_alias_name
                        check_alias_name(key)
                    continue
                path = validate_field_path(key)
                if path not in assignable:  # exact names a superuser may assign
                    paths.append(path)
                keyword_args[path] = literal(value)
        elif isinstance(expr, str):
            # A bare name is a field to select, group or order by.
            text = str(expr)
            sign = "-" if text.startswith("-") else ""
            paths.append(validate_field_path(text[len(sign):]))
            positional_args.append(sign + paths[-1])
        elif (isinstance(expr, tuple) and expr[0] == 'UnaryOp'
                and isinstance(expr[1], str) and isinstance(expr[2], ast.USub)):
            paths.append(validate_field_path(str(expr[1])))
            positional_args.append("-" + paths[-1])
        else:
            positional_args.append(as_expression(expr))
    if check_paths:
        from events.search_commands.util import check_current_path
        for path in paths:
            check_current_path(path, aliases)
    return positional_args, keyword_args


def validate_field_names(names):
    """Return a list of plain field paths, refusing anything else."""
    out = []
    for name in names:
        if not isinstance(name, str):
            raise ValueError("Field names must be plain names")
        out.append(validate_field_path(str(name)))
    from events.search_commands.util import check_current_path
    for path in out:
        check_current_path(path)
    return out
