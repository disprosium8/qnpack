"""
network/topology.py
-------------------
Read the topology file and turn it into nodes.

This module answers "what exists": QPUs, BSMs, and the controller. It does
not connect anything — see :mod:`.channels` for that.

All physical parameters are **required** from ``parameters.yml`` — no
hardcoded defaults.
"""
import json
import logging
import os
from collections.abc import Mapping

import netsquid as ns
from munch import munchify
from netsquid.components.clock import Clock
from netsquid.nodes import Node

from qnpack.common.config import require_cfg
from qnpack.dqc.config import resolve_formalism
from qnpack.dqc.hardware import HardwareInventory, HardwarePoint, HardwareProfileCatalog, resolve_hardware
from qnpack.dqc.models.node_builder import (
    QPUNodeBuilder,
    create_bsm_nodes_from_topology,
)

log = logging.getLogger(__name__)

def load_topology(topology_file, base_dir=None):
    """Load topology from a local JSON file.

    Parameters
    ----------
    topology_file : str or None
        Path to the topology JSON file, supplied by configuration or caller.
        Relative paths are resolved against *base_dir* when that is set.
    base_dir : str or None
        Directory to resolve a relative *topology_file* against.

    Returns
    -------
    list
        Parsed topology data.
    """
    if base_dir is not None and not os.path.isabs(topology_file):
        topology_file = os.path.join(base_dir, topology_file)

    with open(topology_file, "r") as f:
        data = json.load(f)

    log.debug(f"Loaded topology from {topology_file}")
    log.debug(
        f"Topology: {data[0]['num_nodes']} nodes, "
        f"{data[0]['num_channels']} channels"
    )
    return data


def _legacy_config(point: HardwarePoint):
    """Apply the shared legacy profile to a copy, keeping raw sweep values for replay."""
    cfg = munchify(point.parameters)
    profile = point.inventory.profile(1)
    cfg.memory.update(T1=profile.t1_ns, T2=profile.t2_ns)
    cfg.qpu.update(
        one_q_depolar_prob=profile.one_q_error,
        two_q_depolar_prob=profile.two_q_error,
        emission_fidelity=profile.emission_fidelity,
        collection_efficiency=profile.collection_efficiency,
    )
    cfg.gate_durations.update(
        one_q_gate_duration=profile.single_qubit_ns,
        two_q_gate_duration=profile.cnot_ns,
    )
    return cfg


def _construction_inputs(cfg, topology_data, processor_factory):
    """Select the legacy path or validate every local STAB profile before construction."""
    if isinstance(cfg, HardwarePoint):
        point = cfg
        if HardwareProfileCatalog.from_params(point.parameters) != point.catalog:
            raise ValueError("QPU parameters changed after resolution. Resolve the hardware again.")
        if HardwareInventory.from_topology(point.catalog, topology_data) != point.inventory:
            raise ValueError("Resolved QPU inventory differs from topology positions or roles")
        if point.catalog.legacy and processor_factory is None:
            return _legacy_config(point), None
    elif processor_factory is None and not hasattr(cfg, "hardware"):
        logical = getattr(cfg, "logical", None)
        if isinstance(logical, Mapping) and "hardware_profile_file" in logical:
            raise ValueError("Replace logical.hardware_profile_file with hardware.profiles in parameters.yml")
        return cfg, None
    else:
        point = resolve_hardware(cfg, topology_data)
    if processor_factory is None:
        raise ValueError("Named QPU hardware requires an explicit processor_factory")
    if point.catalog.legacy:
        raise ValueError("Legacy DQC uses its default processor. Supply hardware.profiles for local STAB.")
    cfg = munchify(point.parameters)
    if resolve_formalism(cfg) != ns.QFormalism.STAB or ns.get_qstate_formalism() != ns.QFormalism.STAB:
        raise ValueError("Local QPU construction requires sim.formalism and NetSquid to select STAB")
    for entry in point.inventory.nodes:
        entry.as_qpu_spec()
    return cfg, point.inventory


def create_qpu_nodes(cfg, topology_data, fiber_depolar_rate, *, processor_factory=None):
    """Build the QPU nodes described by *topology_data*.

    Node count and per-QPU qubit counts come from the topology file, which
    is authoritative: ``create_nodes_from_topology`` overrides both, so the
    ``cfg`` values are only fallbacks for the (unused) path that builds QPUs
    without a topology.

    Pass a processor_factory(name, entry) for local STAB construction from
    a named catalog or a resolved HardwarePoint. No legacy fields are required
    in that case.

    Returns
    -------
    tuple
        ``(qpu_nodes, qpu_info)``
    """
    cfg, inventory = _construction_inputs(cfg, topology_data, processor_factory)
    return _create_qpu_nodes(cfg, topology_data, fiber_depolar_rate, inventory, processor_factory)


def _create_qpu_nodes(cfg, topology_data, fiber_depolar_rate, inventory, processor_factory):
    if inventory is not None:
        return QPUNodeBuilder._create_nodes_from_inventory(
            topology_data, inventory, processor_factory=processor_factory,
            missing_length_km=require_cfg(cfg.channel, 'missing_length_km', 'channel'),
        )
    builder = QPUNodeBuilder(
        n=require_cfg(cfg.qpu, 'num_qpu_nodes', 'qpu'),
        num_qubits=require_cfg(cfg.qpu, 'qubits', 'qpu'),
        T1=float(require_cfg(cfg.memory, 'T1', 'memory')),
        T2=float(require_cfg(cfg.memory, 'T2', 'memory')),
        two_q_depolar_prob=require_cfg(cfg.qpu, 'two_q_depolar_prob', 'qpu'),
        one_q_depolar_prob=require_cfg(cfg.qpu, 'one_q_depolar_prob', 'qpu'),
        emission_fidelity=require_cfg(cfg.qpu, 'emission_fidelity', 'qpu'),
        collection_efficiency=require_cfg(cfg.qpu, 'collection_efficiency', 'qpu'),
        one_q_gate_duration=require_cfg(
            cfg.gate_durations, 'one_q_gate_duration', 'gate_durations'
        ),
        two_q_gate_duration=require_cfg(
            cfg.gate_durations, 'two_q_gate_duration', 'gate_durations'
        ),
        fiber_depolar_rate=fiber_depolar_rate,
        missing_length_km=require_cfg(cfg.channel, 'missing_length_km', 'channel'),
    )
    return builder.create_nodes_from_topology(topology_data)


def create_bsm_nodes(cfg, topology_data):
    """Build the BSM nodes described by *topology_data*.

    All BSM parameters are **required** from ``parameters.yml``.

    Returns
    -------
    tuple
        ``(bsm_nodes, bsm_info)``
    """
    return create_bsm_nodes_from_topology(
        topology_data,
        detection_window=require_cfg(cfg.bsm, 'detection_window', 'bsm'),
        system_delay=require_cfg(cfg.bsm, 'system_delay', 'bsm'),
        coupling_efficiency=require_cfg(cfg.bsm, 'coupling_efficiency', 'bsm'),
        deterministic_bsm=require_cfg(cfg.bsm, 'deterministic_bsm', 'bsm'),
        detector_dead_time=require_cfg(cfg.bsm, 'detector_dead_time', 'bsm'),
        error_on_fail=require_cfg(cfg.bsm, 'error_on_fail', 'bsm'),
        clock_hz=require_cfg(cfg.clock, 'HZ', 'clock'),
        max_ticks=require_cfg(cfg.clock, 'max_ticks', 'clock'),
        missing_length_km=require_cfg(cfg.channel, 'missing_length_km', 'channel'),
    )


def create_controller_node(cfg, num_qpu_nodes, num_bsm_nodes):
    """Build the central controller, with one port trio per QPU and BSM.

    Each peer gets a clock, a control, and a comm port; the controller also
    carries the simulation clock as a subcomponent.

    Returns
    -------
    Node
    """
    port_names = []
    for i in range(1, num_qpu_nodes + 1):
        port_names += [f"clk{i}_port", f"ctrl{i}_port", f"comm{i}_port"]
    for i in range(1, num_bsm_nodes + 1):
        port_names += [
            f"clk_bsm{i}_port", f"ctrl_bsm{i}_port", f"comm_bsm{i}_port"
        ]

    ctrl = Node("Central Controller", port_names=port_names)
    ctrl.add_subcomponent(
        Clock("CtrlCLK", cfg.clock.HZ, max_ticks=cfg.clock.max_ticks)
    )
    return ctrl
