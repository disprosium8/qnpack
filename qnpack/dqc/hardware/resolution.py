"""Resolve independent hardware sweep points without starting a DQC simulation."""

from collections.abc import Mapping
from copy import copy, deepcopy
from dataclasses import asdict, dataclass
from itertools import product
from pathlib import Path

from qnpack.common.config import Config
from .catalog import HardwareProfileCatalog, _SWEEP_FIELDS
from .inventory import HardwareInventory


@dataclass(frozen=True, slots=True)
class HardwarePoint:
    """One configuration snapshot. Its immutable inventory is safe to bind later."""

    catalog: HardwareProfileCatalog
    inventory: HardwareInventory
    parameters: dict

    def manifest(self) -> dict:
        """Return JSON-compatible hardware provenance, independent of live objects."""
        return {
            "schema_version": 0 if self.catalog.legacy else 1,
            "catalog_hash": self.catalog.catalog_hash,
            "profiles": {name: asdict(profile) for name, profile in self.catalog.profiles.items()},
            "nodes": [
                {"node_id": node.node_id, "qpu_id": node.qpu_id,
                 "profile": node.profile_name, "profile_hash": node.profile_hash,
                 "assignment_source": node.assignment_source, "positions": list(node.positions)}
                for node in self.inventory.nodes
            ],
        }


def _override(config, key, value):
    """Require complete named profiles and preserve the DQC sweep field list."""
    if not isinstance(key, str):
        raise ValueError(f"Expected a string sweep key, got {key!r}")
    if key.startswith("hardware.profiles."):
        if "hardware" not in config:
            raise ValueError(f"{key} requires a hardware catalog")
        parts = key.removeprefix("hardware.profiles.").rsplit(".", 2)
        if len(parts) != 3:
            raise ValueError(f"Expected hardware.profiles.<name>.<section>.<field>, got {key}")
        path = ("hardware", "profiles", *parts)
    else:
        section = _SWEEP_FIELDS.get(key)
        if section is None:
            raise ValueError(f"Unknown sweep field {key!r}")
        if "hardware" in config and section != "channel":
            raise ValueError(f"Ambiguous global {key!r}. Use hardware.profiles.<name>.<section>.<field>")
        path = (section, key)
    dest = config
    for part in path[:-1]:
        if not isinstance(dest.get(part), Mapping):
            raise ValueError(f"Unknown sweep field {key!r}")
        # A YAML alias can share any submapping with another profile.
        # Deep-copying the document alone retains those references.
        dest[part] = copy(dest[part])
        dest = dest[part]
    if path[0] == "hardware" and path[-1] not in dest:
        raise ValueError(f"Unknown sweep field {key!r}")
    dest[path[-1]] = value


def _options(value, name):
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ValueError(f"Expected a mapping for {name}")
    return value


def resolve_hardware(cfg, topology_data, *, overrides=None) -> HardwarePoint:
    """Join a Config or mapping to DQC topology data without mutating the caller."""
    source = cfg._munch if isinstance(cfg, Config) else cfg
    if not isinstance(source, Mapping):
        raise ValueError("Expected a DQC Config or parameter mapping")
    snapshot = deepcopy(source)
    for key, value in _options(overrides, "overrides").items():
        _override(snapshot, key, value)
    catalog = HardwareProfileCatalog.from_params(snapshot)
    inventory = HardwareInventory.from_topology(catalog, topology_data)
    return HardwarePoint(catalog, inventory, snapshot)


def hardware_sweep(cfg, topology_data, *, varying_params=None, fixed_params=None):
    """Resolve a Cartesian sweep with the existing varying > fixed > YAML precedence."""
    axes = _options(varying_params, "varying_params")
    fixed = _options(fixed_params, "fixed_params")
    for key, values in axes.items():
        if not isinstance(values, (list, tuple)) or not values:
            raise ValueError(f"Expected a nonempty sweep for {key}")
    # Keep legacy build_sweep order even if the caller supplies axes in reverse.
    names = [key for key in _SWEEP_FIELDS if key in axes]
    names.extend(key for key in axes if key not in _SWEEP_FIELDS)
    for values in product(*(axes[key] for key in names)):
        yield resolve_hardware(cfg, topology_data, overrides={**fixed, **dict(zip(names, values))})


def load_hardware(parameter_file, *, base_dir=None, overrides=None) -> HardwarePoint:
    """Read parameters and topology relative to the parameter file unless overridden."""
    from ..network.topology import load_topology

    cfg = Config(parameter_file)
    directory = Path(parameter_file).resolve().parent if base_dir is None else base_dir
    topology = load_topology(cfg.topology.file, base_dir=directory)
    return resolve_hardware(cfg, topology, overrides=overrides)
