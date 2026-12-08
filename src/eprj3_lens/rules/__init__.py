"""Extensible ESLint + pytest-style deterministic check framework for eprj3-lens.

Importing this package automatically registers all built-in universal rules and
optional profile rules into ``DEFAULT_REGISTRY``.
"""

from . import builtin_file as _builtin_file  # noqa: F401
from . import builtin_geometry as _builtin_geometry  # noqa: F401
from . import builtin_gerber as _builtin_gerber  # noqa: F401
from . import builtin_universal as _builtin_universal  # noqa: F401
from . import builtin_profiles as _builtin_profiles  # noqa: F401
from .core import (
    DEFAULT_REGISTRY,
    PROFILES_DIR,
    CheckContext,
    Finding,
    PhysicsFixture,
    RuleCategory,
    RuleDefinition,
    RuleFunc,
    RuleRegistry,
    RuleSpec,
    SeverityLevel,
    gerber_layer_to_shapely,
    list_builtin_profiles,
    load_external_rules,
    load_profile,
    parse_param_overrides,
    rule,
    run_checks,
    summarize_check_report,
)

__all__ = [
    "DEFAULT_REGISTRY",
    "PROFILES_DIR",
    "CheckContext",
    "Finding",
    "PhysicsFixture",
    "RuleCategory",
    "RuleDefinition",
    "RuleFunc",
    "RuleRegistry",
    "RuleSpec",
    "SeverityLevel",
    "gerber_layer_to_shapely",
    "list_builtin_profiles",
    "load_external_rules",
    "load_profile",
    "parse_param_overrides",
    "rule",
    "run_checks",
    "summarize_check_report",
]
