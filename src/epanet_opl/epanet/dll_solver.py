"""Run steady-state hydraulics through the native EPANET 2.2 toolkit DLL.

``EpanetDll`` declares ctypes signatures and checks the toolkit version.
``Epanet22Solver`` creates an isolated temporary candidate INP and exposes a
reusable session; the session updates pipe properties and obtains pressures,
velocities and baseline flow topology. Cleanup closes hydraulics and the
project even after failure. Fatal errors and unusable hydraulic warnings do
not become feasible results.

The caller supplies the Windows DLL path; this module neither bundles nor
downloads EPANET. Dependencies: standard-library ctypes, math, temporary
files and context managers; core solver/network types and the INP writer.
"""

import ctypes
import math
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

from epanet_opl.core.contracts import HydraulicResult, PipeSetting
from epanet_opl.core.network import Network, PipeStatus
from epanet_opl.epanet.inp_writer import write_candidate_inp

EN_PRESSURE = 11
EN_VELOCITY = 9
EN_DIAMETER = 0
EN_FLOW = 8
EN_ROUGHNESS = 2
EN_NOSAVE = 0
EN_MAXMSG = 255

# Codes below this are EPANET warnings; the analysis still ran.
_FIRST_ERROR_CODE = 100
# Warning 1: not converged (hydraulically unbalanced). Warning 2: disconnected nodes.
_UNUSABLE_WARNING_CODES = frozenset({1, 2})

_MIN_VERSION = 20200
_MAX_VERSION_EXCLUSIVE = 20300


class SolverConfigurationError(RuntimeError):
    """The EPANET DLL could not be loaded or is not EPANET 2.2."""


class EpanetDll:
    """Thin typed binding for the project-handle EPANET 2.2 functions used here."""

    def __init__(self, dll_path: str | Path) -> None:
        path = Path(dll_path)
        if not path.is_file():
            raise SolverConfigurationError(f"EPANET DLL not found: {path}")
        try:
            self._lib = ctypes.WinDLL(str(path.resolve()))
        except OSError as error:
            raise SolverConfigurationError(
                f"Cannot load {path} (a 64-bit DLL is required for 64-bit Python): {error}"
            ) from error
        self.path = path.resolve()
        self._declare()
        self.version = self._read_version()
        if not _MIN_VERSION <= self.version < _MAX_VERSION_EXCLUSIVE:
            raise SolverConfigurationError(
                f"EPANET 2.2 is required; {path} reports version code {self.version}."
            )

    def _declare(self) -> None:
        lib = self._lib
        handle, c_int, c_double = ctypes.c_void_p, ctypes.c_int, ctypes.c_double
        # ctypes must know argument and return types before calling native code.
        signatures = {
            "EN_createproject": [ctypes.POINTER(handle)],
            "EN_deleteproject": [handle],
            "EN_open": [handle, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p],
            "EN_close": [handle],
            "EN_openH": [handle],
            "EN_initH": [handle, c_int],
            "EN_runH": [handle, ctypes.POINTER(ctypes.c_long)],
            "EN_closeH": [handle],
            "EN_getnodeindex": [handle, ctypes.c_char_p, ctypes.POINTER(c_int)],
            "EN_getlinkindex": [handle, ctypes.c_char_p, ctypes.POINTER(c_int)],
            "EN_getlinknodes": [handle, c_int, ctypes.POINTER(c_int), ctypes.POINTER(c_int)],
            "EN_getnodevalue": [handle, c_int, c_int, ctypes.POINTER(c_double)],
            "EN_getlinkvalue": [handle, c_int, c_int, ctypes.POINTER(c_double)],
            "EN_setlinkvalue": [handle, c_int, c_int, c_double],
            "EN_geterror": [c_int, ctypes.c_char_p, c_int],
            "EN_getversion": [ctypes.POINTER(c_int)],
        }
        for name, argtypes in signatures.items():
            try:
                function = getattr(lib, name)
            except AttributeError as error:
                raise SolverConfigurationError(f"{self.path} lacks required function {name}.") from error
            function.argtypes = argtypes
            function.restype = c_int

    def _read_version(self) -> int:
        version = ctypes.c_int()
        code = self._lib.EN_getversion(ctypes.byref(version))
        if code != 0:
            raise SolverConfigurationError(f"EN_getversion failed with code {code}.")
        return version.value

    def error_text(self, code: int) -> str:
        buffer = ctypes.create_string_buffer(EN_MAXMSG + 1)
        self._lib.EN_geterror(code, buffer, EN_MAXMSG)
        text = buffer.value.decode("ascii", errors="replace").strip()
        return text or f"EPANET code {code}"

    def create_project(self) -> ctypes.c_void_p:
        handle = ctypes.c_void_p()
        code = self._lib.EN_createproject(ctypes.byref(handle))
        if code != 0:
            raise SolverConfigurationError(f"EN_createproject failed: {self.error_text(code)}")
        return handle

    def delete_project(self, handle: ctypes.c_void_p) -> None:
        self._lib.EN_deleteproject(handle)

    def open(self, handle: ctypes.c_void_p, inp: Path, report: Path) -> int:
        return self._lib.EN_open(handle, _ansi(inp), _ansi(report), b"")

    def close(self, handle: ctypes.c_void_p) -> None:
        self._lib.EN_close(handle)

    def open_hydraulics(self, handle: ctypes.c_void_p) -> int:
        return self._lib.EN_openH(handle)

    def init_hydraulics(self, handle: ctypes.c_void_p) -> int:
        return self._lib.EN_initH(handle, EN_NOSAVE)

    def run_hydraulics(self, handle: ctypes.c_void_p) -> int:
        time = ctypes.c_long()
        return self._lib.EN_runH(handle, ctypes.byref(time))

    def close_hydraulics(self, handle: ctypes.c_void_p) -> None:
        self._lib.EN_closeH(handle)

    def node_pressure(self, handle: ctypes.c_void_p, node_id: str) -> float:
        index = self._index(self._lib.EN_getnodeindex, handle, node_id)
        return self._value(self._lib.EN_getnodevalue, handle, index, EN_PRESSURE)

    def link_velocity(self, handle: ctypes.c_void_p, link_id: str) -> float:
        index = self._index(self._lib.EN_getlinkindex, handle, link_id)
        return self._value(self._lib.EN_getlinkvalue, handle, index, EN_VELOCITY)

    def node_index(self, handle: ctypes.c_void_p, node_id: str) -> int:
        return self._index(self._lib.EN_getnodeindex, handle, node_id)

    def link_index(self, handle: ctypes.c_void_p, link_id: str) -> int:
        return self._index(self._lib.EN_getlinkindex, handle, link_id)

    def link_nodes(self, handle: ctypes.c_void_p, index: int) -> tuple[int, int]:
        first, second = ctypes.c_int(), ctypes.c_int()
        code = self._lib.EN_getlinknodes(handle, index, ctypes.byref(first), ctypes.byref(second))
        if code:
            raise RuntimeError(f"Could not get link nodes: {self.error_text(code)}")
        return first.value, second.value

    def node_value(self, handle: ctypes.c_void_p, index: int, prop: int) -> float:
        return self._value(self._lib.EN_getnodevalue, handle, index, prop)

    def link_value(self, handle: ctypes.c_void_p, index: int, prop: int) -> float:
        return self._value(self._lib.EN_getlinkvalue, handle, index, prop)

    def set_link_value(self, handle: ctypes.c_void_p, index: int, prop: int, value: float) -> None:
        code = self._lib.EN_setlinkvalue(handle, index, prop, value)
        if code:
            raise RuntimeError(f"Could not set link property: {self.error_text(code)}")

    def _index(self, function, handle: ctypes.c_void_p, object_id: str) -> int:
        index = ctypes.c_int()
        code = function(handle, object_id.encode("ascii"), ctypes.byref(index))
        if code != 0:
            raise RuntimeError(f"ID {object_id}: {self.error_text(code)}")
        return index.value

    def _value(self, function, handle: ctypes.c_void_p, index: int, prop: int) -> float:
        value = ctypes.c_double()
        code = function(handle, index, prop, ctypes.byref(value))
        if code != 0:
            raise RuntimeError(self.error_text(code))
        return value.value


def _ansi(path: Path) -> bytes:
    """EPANET opens files with the ANSI code page; paths must be representable in it."""
    return str(path).encode("mbcs")


class Epanet22Solver:
    """``HydraulicSolver`` implementation using the EPANET 2.2 DLL."""

    def __init__(self, dll_path: str | Path) -> None:
        self._dll = EpanetDll(dll_path)

    @property
    def dll_path(self) -> Path:
        return self._dll.path

    @property
    def version_code(self) -> int:
        return self._dll.version

    def evaluate(
        self,
        network: Network,
        pipe_settings: Mapping[str, PipeSetting],
        demand_multiplier: float,
    ) -> HydraulicResult:
        try:
            with self.session(network, demand_multiplier) as session:
                return session.evaluate(network, pipe_settings, demand_multiplier)
        except (UnicodeEncodeError, RuntimeError) as error:
            return HydraulicResult(
                {}, {}, False, f"Solver call failed: {error}", flow_units=network.options.flow_units
            )

    @contextmanager
    def session(self, network: Network, demand_multiplier: float) -> Iterator["_EpanetSession"]:
        with tempfile.TemporaryDirectory(prefix="epanet_opl_") as directory:
            work = Path(directory)
            inp = write_candidate_inp(network, {}, demand_multiplier, work / "candidate.inp")
            dll = self._dll
            handle = dll.create_project()
            opened = False
            hydraulics_open = False
            session = None
            try:
                code = dll.open(handle, inp, work / "candidate.rpt")
                if code >= _FIRST_ERROR_CODE:
                    raise RuntimeError(f"Could not open candidate: {dll.error_text(code)}")
                opened = True
                warnings = (dll.error_text(code),) if code else ()
                code = dll.open_hydraulics(handle)
                if code >= _FIRST_ERROR_CODE:
                    raise RuntimeError(f"Hydraulic setup failed: {dll.error_text(code)}")
                hydraulics_open = True
                if code:
                    warnings += (dll.error_text(code),)
                session = _EpanetSession(dll, handle, network, demand_multiplier, warnings)
                yield session
            finally:
                # Close in reverse order of acquisition, including partial setup.
                if session is not None:
                    session._closed = True
                if hydraulics_open:
                    dll.close_hydraulics(handle)
                if opened:
                    dll.close(handle)
                dll.delete_project(handle)


class _EpanetSession:
    def __init__(
        self, dll: EpanetDll, handle: ctypes.c_void_p, network: Network,
        demand_multiplier: float, warnings: tuple[str, ...],
    ) -> None:
        self._dll = dll
        self._handle = handle
        self._network = network
        self._demand_multiplier = demand_multiplier
        self._warnings = warnings
        self._closed = False
        self._nodes = {node.id: dll.node_index(handle, node.id) for node in network.junctions}
        self._pipes = {pipe.id: dll.link_index(handle, pipe.id) for pipe in network.pipes}
        # Keep original values so a later candidate can undo earlier changes.
        self._original = {
            pipe_id: (
                dll.link_value(handle, index, EN_DIAMETER),
                dll.link_value(handle, index, EN_ROUGHNESS),
            )
            for pipe_id, index in self._pipes.items()
        }
        self._current = dict(self._original)

    def topology_pipe_indices(self, pipe_ids: tuple[str, ...]) -> tuple[int, ...]:
        if self._closed:
            raise RuntimeError("EPANET session is closed.")
        return tuple(self._pipes[pipe_id] for pipe_id in pipe_ids)

    def baseline_flow_topology(
        self, pipe_indices: tuple[int, ...], baseline_diameter: float,
        fixed_settings: Mapping[str, PipeSetting],
    ) -> tuple[int, list[tuple[int, int, int, float]], tuple[str, ...]]:
        selected = set(pipe_indices)
        settings = dict(fixed_settings)
        settings.update({
            pipe_id: PipeSetting(baseline_diameter)
            for pipe_id, index in self._pipes.items() if index in selected
        })
        result = self.evaluate(self._network, settings, self._demand_multiplier)
        if not result.converged:
            raise RuntimeError(f"Telescoping baseline hydraulic solve failed: {result.message}")
        source = self._dll.node_index(self._handle, self._network.reservoir.id)
        edges = [
            (self._pipes[pipe.id], *self._dll.link_nodes(self._handle, self._pipes[pipe.id]),
             self._dll.link_value(self._handle, self._pipes[pipe.id], EN_FLOW))
            for pipe in self._network.pipes if pipe.status is PipeStatus.OPEN
        ]
        return source, edges, result.warnings

    def evaluate(
        self, network: Network, pipe_settings: Mapping[str, PipeSetting], demand_multiplier: float
    ) -> HydraulicResult:
        if self._closed:
            raise RuntimeError("EPANET session is closed.")
        if network is not self._network or demand_multiplier != self._demand_multiplier:
            raise ValueError("EPANET session network and demand multiplier cannot change.")
        unknown = set(pipe_settings) - self._pipes.keys()
        if unknown:
            raise ValueError(f"Unknown pipe IDs in candidate: {', '.join(sorted(unknown))}")
        for pipe_id, setting in pipe_settings.items():
            if (
                not math.isfinite(setting.diameter) or setting.diameter <= 0
                or (setting.roughness is not None and (
                    not math.isfinite(setting.roughness) or setting.roughness <= 0
                ))
            ):
                raise ValueError(f"Pipe {pipe_id} needs a positive finite diameter and roughness.")
        units = network.options.flow_units
        dll, handle = self._dll, self._handle
        warnings = list(self._warnings)
        try:
            for pipe_id, index in self._pipes.items():
                setting = pipe_settings.get(pipe_id)
                original_diameter, original_roughness = self._original[pipe_id]
                desired = (
                    setting.diameter if setting is not None else original_diameter,
                    setting.roughness if setting is not None and setting.roughness is not None
                    else original_roughness,
                )
                current = list(self._current[pipe_id])
                for position, prop in enumerate((EN_DIAMETER, EN_ROUGHNESS)):
                    if desired[position] != current[position]:
                        dll.set_link_value(handle, index, prop, desired[position])
                        current[position] = desired[position]
                        # Record each successful update, even if a later call fails.
                        self._current[pipe_id] = (current[0], current[1])
            code = dll.init_hydraulics(handle)
            if code >= _FIRST_ERROR_CODE:
                return HydraulicResult(
                    {}, {}, False, f"Hydraulic setup failed: {dll.error_text(code)}", tuple(warnings), code, units
                )
            if code:
                warnings.append(dll.error_text(code))

            code = dll.run_hydraulics(handle)
            if code >= _FIRST_ERROR_CODE:
                return HydraulicResult(
                    {}, {}, False, f"Hydraulic solve failed: {dll.error_text(code)}", tuple(warnings), code, units
                )
            if code:
                warnings.append(dll.error_text(code))

            pressures = {
                node_id: dll.node_value(handle, index, EN_PRESSURE)
                for node_id, index in self._nodes.items()
            }
            velocities = {
                pipe_id: dll.link_value(handle, index, EN_VELOCITY)
                for pipe_id, index in self._pipes.items()
            }
            usable = code not in _UNUSABLE_WARNING_CODES
            message = "" if usable else f"Hydraulic result not usable: {dll.error_text(code)}"
            return HydraulicResult(pressures, velocities, usable, message, tuple(warnings), code, units)
        except RuntimeError as error:
            return HydraulicResult({}, {}, False, f"Solver call failed: {error}", tuple(warnings), flow_units=units)
