"""Core ESLint + pytest-style extensible deterministic check framework for eprj3-lens.

Provides:
- ``Finding`` structured check result dataclass
- ``PhysicsFixture`` read-only 2D physics fixture injected on ``CheckContext.physics``
- ``CheckContext`` holding read-only ``board``, lazy ``spatial``, lazy ``fab``/``fab_geom``, ``physics``, and ``params``
- ``RuleSpec``, ``RuleRegistry``, ``DEFAULT_REGISTRY``, and the ``@rule(...)`` decorator
- ``load_external_rules`` dynamic Python rule loader (pytest-style)
- ``load_profile`` YAML profile loader with ``extends`` inheritance
- ``parse_param_overrides`` CLI ``--param rule_id.key=val`` parser
- ``run_checks`` orchestrator producing structured JSON reports + optional hotspot microscope PNGs
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Literal, Optional, Sequence, Set, Tuple

import yaml
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from ..models import BBox, BoardModel, FabPack, GerberLayer
from ..spatial import SpatialIndex

RuleCategory = Literal["file", "geometry", "gerber", "physics"]
SeverityLevel = Literal["ERROR", "WARNING", "INFO"]

PROFILES_DIR: Path = Path(__file__).resolve().parent / "profiles"

_VALID_SEVERITIES = frozenset({"ERROR", "WARNING", "INFO"})


@dataclass
class Finding:
    """Structured deterministic finding emitted by a ``@rule`` check function."""

    rule_id: str
    severity: str = "ERROR"
    message: str = ""
    location_mm: Optional[Tuple[float, float]] = None
    bbox_mm: Optional[Tuple[float, float, float, float]] = None
    metrics: Dict[str, Any] = field(default_factory=dict)
    suggested_view: Optional[Dict[str, Any]] = None
    snapshot_png: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "rule_id": self.rule_id,
            "severity": self.severity,
            "message": self.message,
            "location_mm": [round(float(self.location_mm[0]), 3), round(float(self.location_mm[1]), 3)]
            if self.location_mm is not None
            else None,
            "bbox_mm": [round(float(v), 3) for v in self.bbox_mm]
            if self.bbox_mm is not None
            else None,
            "metrics": self.metrics,
            "suggested_view": self.suggested_view,
            "snapshot_png": self.snapshot_png,
        }
        comp = self.metrics.get("component") if isinstance(self.metrics, dict) else None
        if isinstance(comp, str) and comp.strip():
            out["component"] = comp.strip()
        return out


def gerber_layer_to_shapely(gerber: GerberLayer) -> Optional[Any]:
    """Convert a parsed RS-274X ``GerberLayer`` into a Shapely geometry respecting dark/clear polarity."""
    if not gerber.primitives:
        return None

    accum: Optional[Any] = None
    batch: List[Any] = []
    batch_pol: Optional[bool] = None

    def flush() -> None:
        nonlocal accum, batch
        if not batch:
            return
        u = unary_union(batch)
        if batch_pol:
            accum = u if accum is None else accum.union(u)
        else:
            if accum is not None:
                accum = accum.difference(u)
        batch = []

    for prim in gerber.primitives:
        g = None
        if prim.kind == "circle" and prim.radius > 1e-5:
            g = Point(prim.cx, prim.cy).buffer(prim.radius, quad_segs=12)
        elif prim.kind == "polygon" and len(prim.points) >= 3:
            p = Polygon(prim.points)
            if not p.is_valid:
                p = p.buffer(0)
            if not p.is_empty:
                g = p
        elif prim.kind in ("line", "arc") and len(prim.points) >= 2:
            g = LineString(prim.points).buffer(max(0.01, prim.width / 2.0), quad_segs=6)
        if g is None or g.is_empty:
            continue
        if batch_pol is None:
            batch_pol = prim.polarity
        elif batch_pol != prim.polarity:
            flush()
            batch_pol = prim.polarity
        batch.append(g)

    flush()
    return accum


class PhysicsFixture:
    """Thin read-only wrapper around ``eprj3_lens.physics`` injected as ``ctx.physics``.

    Caches rasterized copper grids across multiple rule invocations so external
    and built-in physics rules never re-parse or redundantly rasterize the board.
    """

    def __init__(self, board: BoardModel) -> None:
        self._board = board
        self._grid_cache: Dict[Tuple[str, float], Any] = {}

    def _get_grid(self, net: str, pitch_mm: float) -> Any:
        key = (net, round(float(pitch_mm), 4))
        if key not in self._grid_cache:
            from ..physics import rasterize_net_from_board

            self._grid_cache[key] = rasterize_net_from_board(
                self._board, net, pitch_mm=float(pitch_mm)
            )
        return self._grid_cache[key]

    def solve_ir_drop(
        self,
        net: Optional[str] = None,
        *,
        rail: Optional[Any] = None,
        stackup: Optional[Any] = None,
        current_a: float = 1.0,
        voltage_v: float = 3.3,
        max_ir_drop_mv: float = 50.0,
        source: Optional[str] = None,
        sink: Optional[str] = None,
        copper_spec: str = "1oz",
        substrate: str = "FR4",
        board_thickness_mm: Optional[float] = None,
        ambient_c: float = 25.0,
        pitch_mm: float = 0.2,
    ) -> Any:
        """Run the 2D sparse Kirchhoff DC IR-drop + IPC-2152 thermal solver on ``ctx.board``.

        Accepts either explicit ``rail: RailConfig`` + ``stackup: StackupConfig`` OR
        convenience keyword parameters (``net``, ``current_a``, ``voltage_v``, ``source``,
        ``sink``, ``copper_spec``, ``substrate``).
        """
        from ..physics import (
            RailConfig,
            StackupConfig,
            infer_rail_ports,
            solve_rail_ir_drop,
        )

        if stackup is None:
            sub_norm = "FPC_PI" if str(substrate).strip().upper() in ("FPC", "FPC_PI", "PI") else "FR4"
            stackup = StackupConfig.from_copper(
                copper=copper_spec,
                substrate=sub_norm,  # type: ignore[arg-type]
                board_thickness_mm=board_thickness_mm,
                grid_pitch_mm=float(pitch_mm),
                ambient_temp_c=float(ambient_c),
            )

        if rail is None:
            if not net:
                raise ValueError("solve_ir_drop requires either `rail` or `net`.")
            ports = infer_rail_ports(
                self._board,
                net_name=net,
                nominal_voltage_v=float(voltage_v),
                current_a=float(current_a),
                source_spec=source,
                sink_spec=sink,
            )
            rail = RailConfig(
                net_name=net,
                nominal_voltage_v=float(voltage_v),
                ports=ports,
                max_ir_drop_mv=float(max_ir_drop_mv),
            )

        precomputed = self._get_grid(rail.net_name, stackup.grid_pitch_mm)
        return solve_rail_ir_drop(self._board, rail, stackup, precomputed_grid=precomputed)

    def analyze_return_path(
        self,
        signal_net_or_spec: Any,
        *,
        reference_net: str = "GND",
        signal_layer: Optional[int] = None,
        reference_layer: Optional[int] = None,
        pitch_mm: float = 0.2,
    ) -> Any:
        """Analyze reference-plane split crossings and geodesic return-path detours."""
        from ..physics import (
            ReturnPathSpec,
            analyze_return_path as _analyze_return_path,
            auto_detect_signal_and_ref_layers,
        )

        if isinstance(signal_net_or_spec, ReturnPathSpec):
            spec = signal_net_or_spec
        else:
            sig_net = str(signal_net_or_spec)
            sig_l, ref_l = auto_detect_signal_and_ref_layers(
                self._board, sig_net, reference_net=reference_net
            )
            spec = ReturnPathSpec(
                signal_net=sig_net,
                reference_net=reference_net,
                signal_layer=signal_layer if signal_layer is not None else sig_l,
                reference_layer=reference_layer if reference_layer is not None else ref_l,
            )
        return _analyze_return_path(self._board, spec, pitch_mm=float(pitch_mm))

    def evaluate_decoupling(
        self,
        specs: Optional[Any] = None,
        *,
        stackup: Optional[Any] = None,
        copper_spec: str = "1oz",
        substrate: str = "FR4",
        board_thickness_mm: Optional[float] = None,
        pitch_mm: float = 0.25,
        all_pairs: bool = False,
        nets: Optional[Sequence[str]] = None,
        include_signal_nets: bool = False,
    ) -> Any:
        """Evaluate decoupling capacitor loop distance & inductance for one, many, or auto-discovered specs."""
        from ..physics import (
            DecouplingSpec,
            StackupConfig,
            evaluate_all_decoupling_loops,
            evaluate_decoupling_loop,
        )

        if stackup is None:
            sub_norm = "FPC_PI" if str(substrate).strip().upper() in ("FPC", "FPC_PI", "PI") else "FR4"
            stackup = StackupConfig.from_copper(
                copper=copper_spec,
                substrate=sub_norm,  # type: ignore[arg-type]
                board_thickness_mm=board_thickness_mm,
                grid_pitch_mm=float(pitch_mm),
            )

        if isinstance(specs, DecouplingSpec):
            return evaluate_decoupling_loop(self._board, specs, stackup, pitch_mm=float(pitch_mm))
        spec_list = list(specs) if specs is not None else None
        return evaluate_all_decoupling_loops(
            self._board,
            stackup,
            specs=spec_list,
            pitch_mm=float(pitch_mm),
            all_pairs=all_pairs,
            nets=nets,
            include_signal_nets=include_signal_nets,
        )


class CheckContext:
    """Read-only fixture container injected into every ``@rule`` check function."""

    def __init__(
        self,
        board: BoardModel,
        fab: Optional[FabPack] = None,
        params: Optional[Dict[str, Any]] = None,
        run_format_validate: bool = True,
        *,
        _shared_cache: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.board: BoardModel = board
        self.fab: Optional[FabPack] = fab
        self.params: Dict[str, Any] = dict(params) if params else {}
        self.run_format_validate: bool = run_format_validate
        self._shared_cache: Dict[str, Any] = (
            _shared_cache
            if _shared_cache is not None
            else {"spatial": None, "physics": None, "fab_geoms": {}}
        )
        self._skip_reason: Optional[str] = None
        self._stats: Dict[str, Any] = {}

    @property
    def spatial(self) -> SpatialIndex:
        """Lazy cached STRtree ``SpatialIndex`` over ``ctx.board``."""
        idx = self._shared_cache.get("spatial")
        if idx is None:
            idx = SpatialIndex(self.board)
            self._shared_cache["spatial"] = idx
        return idx

    @property
    def physics(self) -> PhysicsFixture:
        """Lazy cached read-only ``PhysicsFixture`` over ``ctx.board``."""
        phys = self._shared_cache.get("physics")
        if phys is None:
            phys = PhysicsFixture(self.board)
            self._shared_cache["physics"] = phys
        return phys

    def fab_layer(self, role: str) -> Optional[GerberLayer]:
        """Return the raw ``GerberLayer`` for a canonical Gerber role (e.g. 'GTP', 'GTS', 'GBS', 'GTO', 'GKO')."""
        if self.fab is None:
            return None
        return self.fab.gerbers.get(role.upper())

    def fab_geom(self, role: str) -> Optional[Any]:
        """Return lazy cached Shapely geometry for a Gerber layer role (e.g. GTL/GBL/GTS/GBS/GTP/GBP/GTO/GBO/GKO/GME)."""
        if self.fab is None:
            return None
        key = role.upper()
        cache: Dict[str, Any] = self._shared_cache["fab_geoms"]
        if key not in cache:
            layer = self.fab.gerbers.get(key)
            cache[key] = gerber_layer_to_shapely(layer) if layer is not None else None
        return cache[key]

    def param(self, key: str, default: Any = None) -> Any:
        """Fetch a merged rule parameter by key."""
        return self.params.get(key, default)

    def mark_skipped(self, reason: str) -> None:
        """Mark the current rule execution as skipped (e.g. missing optional Gerber layer)."""
        self._skip_reason = reason

    @property
    def skip_reason(self) -> Optional[str]:
        return self._skip_reason

    def record_stat(self, key: str, value: Any) -> None:
        """Record a deterministic per-rule measurement stat (emitted on check summary)."""
        self._stats[key] = value

    @property
    def stats(self) -> Dict[str, Any]:
        return self._stats

    def with_params(self, params: Dict[str, Any]) -> CheckContext:
        """Create a lightweight per-rule context sharing all lazy caches."""
        return CheckContext(
            board=self.board,
            fab=self.fab,
            params=params,
            run_format_validate=self.run_format_validate,
            _shared_cache=self._shared_cache,
        )


RuleFunc = Callable[[CheckContext], Iterable[Finding]]


@dataclass
class RuleSpec:
    """Declarative metadata + callable for a single registered check rule."""

    id: str
    func: RuleFunc
    category: RuleCategory
    tags: Tuple[str, ...] = ()
    default_params: Dict[str, Any] = field(default_factory=dict)
    default_severity: str = "ERROR"
    description: str = ""
    measurement_basis: str = ""
    source: str = "builtin"

    def matches_selector(self, selector: str) -> bool:
        """Match exact rule_id, namespace prefix (e.g. 'geometry' or 'geometry.'), category, or tag."""
        sel = selector.strip()
        if not sel:
            return False
        if sel == "*":
            return True
        if sel == self.id:
            return True
        if sel == self.category:
            return True
        if sel in self.tags:
            return True
        prefix = sel if sel.endswith(".") else f"{sel}."
        if self.id.startswith(prefix):
            return True
        return False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "category": self.category,
            "tags": list(self.tags),
            "default_params": dict(self.default_params),
            "default_severity": self.default_severity,
            "description": self.description,
            "measurement_basis": self.measurement_basis,
            "source": self.source,
        }


RuleDefinition = RuleSpec


class RuleRegistry:
    """Ordered registry of declarative ``@rule`` check specifications."""

    def __init__(self) -> None:
        self._rules: Dict[str, RuleSpec] = {}

    def register(self, spec: RuleSpec) -> RuleSpec:
        self._rules[spec.id] = spec
        return spec

    def get(self, rule_id: str) -> Optional[RuleSpec]:
        return self._rules.get(rule_id)

    def __contains__(self, rule_id: str) -> bool:
        return rule_id in self._rules

    def __len__(self) -> int:
        return len(self._rules)

    def all_ids(self) -> List[str]:
        return list(self._rules.keys())

    def list_rules(
        self,
        *,
        category: Optional[str] = None,
        tag: Optional[str] = None,
    ) -> List[RuleSpec]:
        out = list(self._rules.values())
        if category:
            out = [r for r in out if r.category == category]
        if tag:
            out = [r for r in out if tag in r.tags]
        return out

    def match_selector(self, selector: str) -> List[RuleSpec]:
        return [r for r in self._rules.values() if r.matches_selector(selector)]

    def copy(self) -> RuleRegistry:
        clone = RuleRegistry()
        for rid, spec in self._rules.items():
            clone._rules[rid] = copy.copy(spec)
        return clone


DEFAULT_REGISTRY = RuleRegistry()

# Thread-local-like capture hook used by load_external_rules so external modules
# using `@rule(...)` automatically register into the target registry cleanly.
_CAPTURE_REGISTRY: Optional[RuleRegistry] = None
_CAPTURE_IDS: Optional[List[str]] = None
_CAPTURE_SOURCE: Optional[str] = None


def rule(
    id: str,
    category: RuleCategory,
    tags: Sequence[str] = (),
    default_params: Optional[Dict[str, Any]] = None,
    default_severity: str = "ERROR",
    description: str = "",
    measurement_basis: str = "",
) -> Callable[[RuleFunc], RuleFunc]:
    """Declarative decorator registering a deterministic check function.

    Example::

        from eprj3_lens.rules import rule, Finding

        @rule(id="custom.high_current_vias", category="physics", tags=["power"])
        def check_high_current_vias(ctx):
            res = ctx.physics.solve_ir_drop(net="VBUS", current_a=3.0)
            ...
    """
    sev = str(default_severity).upper()
    if sev not in _VALID_SEVERITIES:
        raise ValueError(f"Invalid default_severity '{default_severity}'. Expected one of {sorted(_VALID_SEVERITIES)}.")

    def decorator(func: RuleFunc) -> RuleFunc:
        target_reg = _CAPTURE_REGISTRY if _CAPTURE_REGISTRY is not None else DEFAULT_REGISTRY
        source = _CAPTURE_SOURCE if _CAPTURE_SOURCE is not None else "builtin"
        desc = description.strip() if description else (func.__doc__ or "").strip().splitlines()[0] if func.__doc__ else ""
        spec = RuleSpec(
            id=id,
            func=func,
            category=category,
            tags=tuple(str(t) for t in tags),
            default_params=dict(default_params) if default_params else {},
            default_severity=sev,
            description=desc,
            measurement_basis=measurement_basis.strip(),
            source=source,
        )
        target_reg.register(spec)
        if _CAPTURE_IDS is not None:
            _CAPTURE_IDS.append(id)
        setattr(func, "_rule_spec", spec)
        return func

    return decorator


def load_external_rules(
    paths: Sequence[str | Path],
    registry: Optional[RuleRegistry] = None,
) -> List[str]:
    """Dynamically import external Python rule files (pytest-style) and capture ``@rule`` definitions."""
    global _CAPTURE_REGISTRY, _CAPTURE_IDS, _CAPTURE_SOURCE

    target = registry if registry is not None else DEFAULT_REGISTRY
    resolved_files: List[Path] = []
    for raw in paths:
        p = Path(raw).resolve()
        if p.is_dir():
            for child in sorted(p.glob("*.py")):
                if not child.name.startswith("_"):
                    resolved_files.append(child)
        elif p.is_file():
            resolved_files.append(p)
        else:
            raise FileNotFoundError(f"External rule file not found: {raw}")

    loaded_ids: List[str] = []
    prev_reg, prev_ids, prev_src = _CAPTURE_REGISTRY, _CAPTURE_IDS, _CAPTURE_SOURCE
    try:
        for fpath in resolved_files:
            file_ids: List[str] = []
            _CAPTURE_REGISTRY = target
            _CAPTURE_IDS = file_ids
            _CAPTURE_SOURCE = str(fpath)

            digest = hashlib.sha1(str(fpath).encode("utf-8")).hexdigest()[:10]
            mod_name = f"eprj3_lens_ext_rule_{fpath.stem}_{digest}"
            spec = importlib.util.spec_from_file_location(mod_name, str(fpath))
            if spec is None or spec.loader is None:
                raise ImportError(f"Unable to load external rule module from {fpath}")
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod
            spec.loader.exec_module(mod)
            loaded_ids.extend(file_ids)
    finally:
        _CAPTURE_REGISTRY = prev_reg
        _CAPTURE_IDS = prev_ids
        _CAPTURE_SOURCE = prev_src

    return loaded_ids


def list_builtin_profiles() -> List[str]:
    """Return sorted names of built-in YAML profiles shipped under ``rules/profiles/``."""
    if not PROFILES_DIR.is_dir():
        return []
    return sorted(p.stem for p in PROFILES_DIR.glob("*.yaml"))


def _normalize_profile_rule_entry(raw_entry: Any) -> Dict[str, Any]:
    """Normalize shorthand or dict rule configuration inside a YAML profile."""
    if isinstance(raw_entry, bool):
        return {"enabled": raw_entry, "severity": None, "params": {}}
    if isinstance(raw_entry, str):
        up = raw_entry.strip().upper()
        if up in ("OFF", "FALSE", "DISABLED", "NONE"):
            return {"enabled": False, "severity": None, "params": {}}
        if up in _VALID_SEVERITIES:
            return {"enabled": True, "severity": up, "params": {}}
        raise ValueError(f"Invalid profile rule shorthand '{raw_entry}'")
    if isinstance(raw_entry, dict):
        enabled = raw_entry.get("enabled", True)
        sev_raw = raw_entry.get("severity")
        sev: Optional[str] = None
        if sev_raw is not None:
            up = str(sev_raw).strip().upper()
            if up == "OFF":
                enabled = False
            elif up in _VALID_SEVERITIES:
                sev = up
            else:
                raise ValueError(f"Invalid profile rule severity '{sev_raw}'")
        params = dict(raw_entry.get("params") or {})
        return {"enabled": bool(enabled), "severity": sev, "params": params}
    raise ValueError(f"Unsupported profile rule entry type: {type(raw_entry).__name__}")


def _resolve_profile_path(profile_name_or_path: str) -> Path:
    candidate = Path(profile_name_or_path)
    if candidate.is_file():
        return candidate.resolve()
    builtin_direct = PROFILES_DIR / profile_name_or_path
    if builtin_direct.is_file():
        return builtin_direct.resolve()
    builtin_yaml = PROFILES_DIR / f"{profile_name_or_path}.yaml"
    if builtin_yaml.is_file():
        return builtin_yaml.resolve()
    builtin_yml = PROFILES_DIR / f"{profile_name_or_path}.yml"
    if builtin_yml.is_file():
        return builtin_yml.resolve()
    avail = ", ".join(list_builtin_profiles())
    raise FileNotFoundError(
        f"Profile '{profile_name_or_path}' not found (available built-in profiles: {avail})"
    )


def load_profile(
    profile_name_or_path: str,
    *,
    _seen: Optional[Set[Path]] = None,
) -> Dict[str, Any]:
    """Load a built-in YAML profile or custom ``.yaml`` path with recursive ``extends`` support."""
    path = _resolve_profile_path(profile_name_or_path)
    seen = set(_seen) if _seen else set()
    if path in seen:
        raise ValueError(f"Circular profile inheritance detected at '{path}'")
    seen.add(path)

    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"Profile '{path}' must be a YAML mapping")

    merged_enable_tags: List[str] = []
    merged_disable_tags: List[str] = []
    merged_rules: Dict[str, Dict[str, Any]] = {}

    extends = raw.get("extends")
    parents: List[str] = []
    if isinstance(extends, str) and extends.strip():
        parents = [extends.strip()]
    elif isinstance(extends, list):
        parents = [str(x).strip() for x in extends if str(x).strip()]

    for parent_ref in parents:
        # Try relative to current profile's directory first for custom YAML files
        rel_candidate = path.parent / parent_ref
        if rel_candidate.is_file():
            parent_prof = load_profile(str(rel_candidate), _seen=seen)
        else:
            parent_prof = load_profile(parent_ref, _seen=seen)
        for t in parent_prof.get("enable_tags", []):
            if t not in merged_enable_tags:
                merged_enable_tags.append(t)
        for t in parent_prof.get("disable_tags", []):
            if t not in merged_disable_tags:
                merged_disable_tags.append(t)
        for rid, rcfg in parent_prof.get("rules", {}).items():
            merged_rules[rid] = {
                "enabled": rcfg["enabled"],
                "severity": rcfg["severity"],
                "params": dict(rcfg.get("params") or {}),
            }

    for t in raw.get("enable_tags") or []:
        ts = str(t).strip()
        if ts and ts not in merged_enable_tags:
            merged_enable_tags.append(ts)
    for t in raw.get("disable_tags") or []:
        ts = str(t).strip()
        if ts and ts not in merged_disable_tags:
            merged_disable_tags.append(ts)

    for rid, raw_entry in (raw.get("rules") or {}).items():
        norm = _normalize_profile_rule_entry(raw_entry)
        if rid in merged_rules:
            prev = merged_rules[rid]
            combined_params = dict(prev.get("params") or {})
            combined_params.update(norm.get("params") or {})
            merged_rules[rid] = {
                "enabled": norm["enabled"],
                "severity": norm["severity"] if norm["severity"] is not None else prev["severity"],
                "params": combined_params,
            }
        else:
            merged_rules[rid] = norm

    return {
        "name": str(raw.get("name") or path.stem),
        "description": str(raw.get("description") or ""),
        "source_path": str(path),
        "extends": parents,
        "enable_tags": merged_enable_tags,
        "disable_tags": merged_disable_tags,
        "rules": merged_rules,
    }


def _coerce_param_value(raw_val: str) -> Any:
    """Auto-convert a CLI string value into bool, None, int, float, or str."""
    s = raw_val.strip()
    if len(s) >= 2 and ((s[0] == '"' and s[-1] == '"') or (s[0] == "'" and s[-1] == "'")):
        return s[1:-1]
    low = s.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if low in ("none", "null"):
        return None
    try:
        if "." not in s and "e" not in low:
            return int(s)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        return s


def parse_param_overrides(raw_params: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    """Parse CLI ``--param rule_id.key=val`` items into ``{rule_id: {key: typed_val}}``."""
    out: Dict[str, Dict[str, Any]] = {}
    for item in raw_params:
        text = str(item).strip()
        if not text:
            continue
        if "=" not in text:
            raise ValueError(f"Invalid --param '{item}': expected format 'rule_id.key=value'")
        lhs, raw_val = text.split("=", 1)
        lhs = lhs.strip()
        if "." not in lhs:
            raise ValueError(
                f"Invalid --param '{item}': expected 'rule_id.key=value' with dotted rule_id and key"
            )
        rule_id, key = lhs.rsplit(".", 1)
        rule_id = rule_id.strip()
        key = key.strip()
        if not rule_id or not key:
            raise ValueError(f"Invalid --param '{item}': empty rule_id or key")
        out.setdefault(rule_id, {})[key] = _coerce_param_value(raw_val)
    return out


def _render_hotspot_snapshots(
    board: BoardModel,
    fab: Optional[FabPack],
    findings: List[Finding],
    out_dir: Path,
    max_hotspot_pngs: int,
) -> List[str]:
    """Auto-render microscope hotspot PNGs for top ERROR/WARNING findings."""
    from ..renderer.raster import Annotation, RenderOptions, render_board_view

    snap_dir = out_dir / "hotspots"
    snap_dir.mkdir(parents=True, exist_ok=True)
    generated: List[str] = []
    seen_keys: Set[Tuple[Any, ...]] = set()

    sev_rank = {"ERROR": 0, "WARNING": 1, "INFO": 2}
    ordered = sorted(findings, key=lambda f: (sev_rank.get(f.severity, 3), f.rule_id))

    snap_idx = 0
    for f in ordered:
        if snap_idx >= max_hotspot_pngs:
            break
        sv = f.suggested_view or {}
        comp = sv.get("component") or f.metrics.get("component")
        if not comp and f.metrics.get("affected_components"):
            aff = f.metrics["affected_components"]
            if isinstance(aff, list) and aff:
                comp = aff[0]
        code = str(f.metrics.get("code") or f.rule_id)
        dedup_key = (f.rule_id, code, comp or f.metrics.get("layer_id") or f.metrics.get("side"))
        if dedup_key in seen_keys:
            continue
        bb = f.bbox_mm
        if bb is None and (not comp or comp not in board.components):
            continue

        seen_keys.add(dedup_key)
        snap_idx += 1

        xy = f.location_mm or (
            ((bb[0] + bb[2]) / 2.0, (bb[1] + bb[3]) / 2.0) if bb is not None else None
        )
        anns = []
        if xy is not None:
            short_lbl = f"{code}" + (f" ({comp})" if comp else "")
            anns.append(Annotation(x_mm=xy[0], y_mm=xy[1], label=short_lbl, severity=f.severity))

        full_board_view = bool(sv.get("full_board")) or code == "GND_FRAGMENTED_ISLANDS"
        opts = RenderOptions(
            focus_component=comp if (comp and comp in board.components and not full_board_view) else None,
            focus_bbox=bb if (bb is not None and (not comp or comp not in board.components or full_board_view)) else None,
            margin_mm=float(sv.get("margin_mm", 2.0)),
            scale_px_per_mm=None if full_board_view else float(sv.get("scale_px_per_mm", 120.0)),
        )
        if sv.get("diff_gerber_layer") and fab and sv["diff_gerber_layer"] in fab.gerbers:
            opts.diff_gerber_layer = str(sv["diff_gerber_layer"])
        elif sv.get("preset"):
            opts.preset = str(sv["preset"])
        if sv.get("color_by_island"):
            opts.color_by_island = str(sv["color_by_island"])
            opts.island_layer = int(sv.get("island_layer", 2))
        if sv.get("highlight_nets"):
            opts.highlight_nets = list(sv["highlight_nets"])

        safe_rule = f.rule_id.replace(".", "_")
        safe_target = str(comp or "board").replace("/", "_").replace("\\", "_")
        snap_path = snap_dir / f"{snap_idx:02d}_{safe_rule}_{safe_target}.png"
        try:
            res = render_board_view(board, opts, output_path=snap_path, fab_pack=fab, annotations=anns)
            if res.output_path:
                f.snapshot_png = res.output_path
                generated.append(res.output_path)
        except Exception as exc:
            f.metrics["snapshot_error"] = str(exc)

    return generated


def run_checks(
    board: BoardModel,
    fab: Optional[FabPack] = None,
    profile: str = "universal",
    select: Optional[Sequence[str]] = None,
    ignore: Optional[Sequence[str]] = None,
    param_overrides: Optional[Dict[str, Dict[str, Any]] | Sequence[str]] = None,
    external_rule_files: Optional[Sequence[str | Path]] = None,
    run_format_validate: bool = True,
    no_format_validate: bool = False,
    out_dir: Optional[str | Path] = None,
    max_hotspot_pngs: int = 8,
    registry: Optional[RuleRegistry] = None,
) -> Dict[str, Any]:
    """Resolve and execute deterministic check rules and return a structured JSON-ready report."""
    effective_run_fv = bool(run_format_validate) and (not bool(no_format_validate))
    working_registry = (registry or DEFAULT_REGISTRY).copy()

    external_ids: Set[str] = set()
    if external_rule_files:
        external_ids.update(load_external_rules(external_rule_files, working_registry))

    prof = load_profile(profile)
    enable_tags = set(prof.get("enable_tags", []))
    disable_tags = set(prof.get("disable_tags", []))
    prof_rules: Dict[str, Dict[str, Any]] = prof.get("rules", {})

    # Normalize param_overrides (accept either dict or list of "rule.key=val" CLI strings)
    parsed_overrides: Dict[str, Dict[str, Any]] = {}
    if isinstance(param_overrides, dict):
        parsed_overrides = {k: dict(v) for k, v in param_overrides.items()}
    elif param_overrides:
        parsed_overrides = parse_param_overrides(param_overrides)

    # Resolve enabled rules
    select_list = [s.strip() for s in (select or ()) if s and s.strip()]
    ignore_list = [s.strip() for s in (ignore or ()) if s and s.strip()]

    enabled_specs: List[RuleSpec] = []
    for spec in working_registry.list_rules():
        if select_list:
            selected = any(spec.matches_selector(sel) for sel in select_list)
        else:
            rule_cfg = prof_rules.get(spec.id)
            if rule_cfg is not None:
                selected = bool(rule_cfg["enabled"])
            elif spec.id in external_ids:
                selected = True
            else:
                tag_set = set(spec.tags)
                selected = bool(tag_set & enable_tags) and not bool(tag_set & disable_tags)

        if not selected:
            continue
        if ignore_list and any(spec.matches_selector(ign) for ign in ignore_list):
            continue
        enabled_specs.append(spec)

    if select_list and not enabled_specs:
        raise ValueError(f"No rules matched --select after filtering: {', '.join(select_list)}")

    base_ctx = CheckContext(
        board=board,
        fab=fab,
        params={},
        run_format_validate=effective_run_fv,
    )

    all_findings: List[Finding] = []
    checks_summary: Dict[str, Any] = {}
    executed_ids: List[str] = []
    rules_passed = 0
    rules_failed = 0
    rules_warned = 0
    rules_skipped = 0

    for spec in enabled_specs:
        executed_ids.append(spec.id)
        rule_cfg = prof_rules.get(spec.id) or {}
        merged_params: Dict[str, Any] = dict(spec.default_params)
        merged_params.update(rule_cfg.get("params") or {})
        merged_params.update(parsed_overrides.get(spec.id) or {})

        rule_ctx = base_ctx.with_params(merged_params)
        t0 = time.perf_counter()
        rule_findings: List[Finding] = []
        rule_error: Optional[str] = None
        try:
            raw_res = spec.func(rule_ctx)
            if raw_res is not None:
                for item in raw_res:
                    if not isinstance(item, Finding):
                        raise TypeError(
                            f"Rule '{spec.id}' yielded {type(item).__name__}; expected Finding"
                        )
                    if not item.rule_id:
                        item.rule_id = spec.id
                    if rule_cfg.get("severity"):
                        item.severity = str(rule_cfg["severity"]).upper()
                    elif not item.severity:
                        item.severity = spec.default_severity
                    rule_findings.append(item)
        except Exception as exc:
            rule_error = f"{type(exc).__name__}: {exc}"
            rule_findings.append(
                Finding(
                    rule_id=spec.id,
                    severity="ERROR",
                    message=f"Rule '{spec.id}' raised an unexpected exception: {rule_error}",
                    metrics={"code": "RULE_EXECUTION_ERROR", "exception": rule_error},
                )
            )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        err_cnt = sum(1 for f in rule_findings if f.severity == "ERROR")
        warn_cnt = sum(1 for f in rule_findings if f.severity == "WARNING")
        info_cnt = sum(1 for f in rule_findings if f.severity == "INFO")

        if rule_ctx.skip_reason is not None and not rule_findings:
            r_status = "SKIPPED"
            rules_skipped += 1
        elif err_cnt > 0:
            r_status = "FAIL"
            rules_failed += 1
        elif warn_cnt > 0:
            r_status = "WARN"
            rules_warned += 1
        else:
            r_status = "PASS"
            rules_passed += 1

        check_entry: Dict[str, Any] = {
            "rule_id": spec.id,
            "category": spec.category,
            "tags": list(spec.tags),
            "source": spec.source,
            "params": merged_params,
            "status": r_status,
            "finding_count": len(rule_findings),
            "errors": err_cnt,
            "warnings": warn_cnt,
            "infos": info_cnt,
            "duration_ms": round(elapsed_ms, 2),
        }
        if rule_ctx.skip_reason is not None:
            check_entry["skip_reason"] = rule_ctx.skip_reason
            check_entry["skipped_reason"] = rule_ctx.skip_reason
        if rule_ctx.stats:
            check_entry["stats"] = dict(rule_ctx.stats)
        if rule_error is not None:
            check_entry["error"] = rule_error
        checks_summary[spec.id] = check_entry
        all_findings.extend(rule_findings)

    generated_snapshots: List[str] = []
    if out_dir is not None and all_findings and max_hotspot_pngs > 0:
        generated_snapshots = _render_hotspot_snapshots(
            board, fab, all_findings, Path(out_dir), max_hotspot_pngs
        )

    error_count = sum(1 for f in all_findings if f.severity == "ERROR")
    warning_count = sum(1 for f in all_findings if f.severity == "WARNING")
    info_count = sum(1 for f in all_findings if f.severity == "INFO")
    if error_count > 0:
        overall_status = "FAIL"
    elif warning_count > 0:
        overall_status = "WARN"
    elif executed_ids and rules_skipped == len(executed_ids):
        overall_status = "SKIPPED"
    else:
        overall_status = "PASS"

    report: Dict[str, Any] = {
        "status": overall_status,
        "profile": prof["name"],
        "board_title": board.title,
        "epcb_path": board.epcb_path,
        "gerber_pack": fab.source_path if fab else None,
        "rules_executed": executed_ids,
        "summary": {
            "rules_executed": len(executed_ids),
            "rules_passed": rules_passed,
            "rules_failed": rules_failed,
            "rules_warned": rules_warned,
            "rules_skipped": rules_skipped,
            "errors": error_count,
            "warnings": warning_count,
            "infos": info_count,
            "total_findings": len(all_findings),
            "hotspot_snapshots": len(generated_snapshots),
        },
        "checks": checks_summary,
        "findings": [f.to_dict() for f in all_findings],
        "generated_snapshots": generated_snapshots,
    }
    report["rules"] = summarize_check_report(report)["rules"]

    report_path_str: Optional[str] = None
    if out_dir is not None:
        out_p = Path(out_dir)
        out_p.mkdir(parents=True, exist_ok=True)
        rp = out_p / "check_report.json"
        report_path_str = str(rp)
        report["report_path"] = report_path_str
        rp.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    return report


def _natural_ref_key(ref: str) -> Tuple[str, int, str]:
    import re as _re

    m = _re.match(r"^([A-Za-z_]+)(\d+)(.*)$", ref.strip())
    if m:
        return (m.group(1).upper(), int(m.group(2)), m.group(3).upper())
    return (ref.strip().upper(), 0, "")


def summarize_check_report(
    report: Dict[str, Any],
    *,
    max_components_per_rule: int = 10,
    max_messages_per_rule: int = 3,
    max_message_chars: int = 220,
) -> Dict[str, Any]:
    """Build a compact deterministic rule summary JSON (< ~8 KB) from a full ``run_checks`` report.

    Preserves overall status/counts, optional ``report_path``, and per-rule affected component
    slices + sample messages without flooding LLM context with hundreds of verbose findings.
    """
    findings_by_rule: Dict[str, List[Dict[str, Any]]] = {}
    for f in report.get("findings", []):
        if isinstance(f, dict):
            rid = str(f.get("rule_id") or "")
            findings_by_rule.setdefault(rid, []).append(f)

    sev_rank = {"ERROR": 0, "WARNING": 1, "INFO": 2}
    checks_map = report.get("checks") or {}
    rule_order = list(report.get("rules_executed") or list(checks_map.keys()))

    compact_rules: List[Dict[str, Any]] = []
    for rid in rule_order:
        chk = checks_map.get(rid) or {}
        r_findings = findings_by_rule.get(rid, [])
        r_findings_sorted = sorted(
            r_findings,
            key=lambda item: sev_rank.get(str(item.get("severity", "INFO")).upper(), 3),
        )

        # Collect unique affected component designators deterministically
        comp_set: Set[str] = set()
        for f in r_findings_sorted:
            metrics = f.get("metrics") if isinstance(f.get("metrics"), dict) else {}
            sv = f.get("suggested_view") if isinstance(f.get("suggested_view"), dict) else {}
            for key in ("component", "designator"):
                val = metrics.get(key)
                if isinstance(val, str) and val.strip():
                    comp_set.add(val.strip())
            for key in ("affected_components", "affected_designators", "missing_in_bom", "missing_in_cpl", "excluded_components"):
                vals = metrics.get(key)
                if isinstance(vals, list):
                    for item in vals:
                        if isinstance(item, str) and item.strip():
                            comp_set.add(item.strip())
            sv_comp = sv.get("component")
            if isinstance(sv_comp, str) and sv_comp.strip():
                comp_set.add(sv_comp.strip())

        sorted_comps = sorted(comp_set, key=_natural_ref_key)
        comps_total = len(sorted_comps)
        comps_truncated = comps_total > max_components_per_rule

        # Collect up to max_messages_per_rule unique concise messages
        sample_msgs: List[str] = []
        seen_msgs: Set[str] = set()
        sample_location = None
        for f in r_findings_sorted:
            msg = str(f.get("message") or "").strip()
            if not msg or msg in seen_msgs:
                continue
            seen_msgs.add(msg)
            if len(msg) > max_message_chars:
                msg = msg[: max_message_chars - 3].rstrip() + "..."
            sample_msgs.append(msg)
            if sample_location is None:
                metrics = f.get("metrics") if isinstance(f.get("metrics"), dict) else {}
                view = f.get("suggested_view") if isinstance(f.get("suggested_view"), dict) else {}
                ref = f.get("component") or metrics.get("component") or metrics.get("designator") or view.get("component")
                location = {k: f[k] for k in ("bbox_mm", "location_mm") if f.get(k) is not None}
                if ref:
                    location["component"] = ref
                if location:
                    sample_location = {"message_index": len(sample_msgs) - 1, "severity": f.get("severity"), **location}
            if len(sample_msgs) >= max_messages_per_rule:
                break

        r_status = str(chk.get("status") or ("FAIL" if any(f.get("severity") == "ERROR" for f in r_findings) else "PASS"))
        err_cnt = int(chk.get("errors", sum(1 for f in r_findings if f.get("severity") == "ERROR")))
        warn_cnt = int(chk.get("warnings", sum(1 for f in r_findings if f.get("severity") == "WARNING")))
        info_cnt = int(chk.get("infos", sum(1 for f in r_findings if f.get("severity") == "INFO")))

        if err_cnt > 0:
            r_sev = "ERROR"
        elif warn_cnt > 0:
            r_sev = "WARNING"
        elif info_cnt > 0:
            r_sev = "INFO"
        else:
            r_sev = "NONE"

        entry: Dict[str, Any] = {
            "rule_id": rid,
            "status": r_status,
            "severity": r_sev,
            "count": int(chk.get("finding_count", len(r_findings))),
            "affected_components": sorted_comps[:max_components_per_rule],
            "affected_components_total": comps_total,
            "affected_components_truncated": comps_truncated,
            "sample_messages": sample_msgs,
        }
        if sample_location:
            entry["sample_location"] = sample_location
        skip_reason = chk.get("skipped_reason") or chk.get("skip_reason")
        if r_status == "SKIPPED" and skip_reason:
            entry["skipped_reason"] = str(skip_reason)
        chk_stats = chk.get("stats")
        if isinstance(chk_stats, dict) and chk_stats:
            entry["stats"] = dict(chk_stats)
        compact_rules.append(entry)

    raw_summary = dict(report.get("summary") or {})
    raw_summary["status"] = report.get("status", "PASS")

    out: Dict[str, Any] = {
        "schema_version": "2.0",
        "status": report.get("status", "PASS"),
        "profile": report.get("profile", "universal"),
        "board_title": report.get("board_title", ""),
        "summary": raw_summary,
        "report_path": report.get("report_path"),
        "rules": compact_rules,
    }
    snaps = report.get("generated_snapshots") or []
    if snaps:
        out["generated_snapshots"] = list(snaps)
    return out
