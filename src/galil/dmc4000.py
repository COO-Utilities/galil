# pyright: reportImplicitOverride=false
"""Motion driver for the Galil DMC-41x3 and DMC-40x0 series controllers."""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import override

import gclib  # pyright: ignore[reportMissingImports]  # Linux and Windows only, requires Galil software

from .base import Channel, GalilBase
from .codes import AxisStatus, StopCode

AXES = ("A", "B", "C", "D", "E", "F", "G", "H")

# Operands read for one axis in a single MG query, in AxisState field order
AXIS_OPERANDS = ("RP", "TP", "TD", "TE", "TV", "TT", "TS", "SC", "MO")
# Abort input (1 when inactive), ELO (nonzero when active), amplifier errors, digital inputs 1 to 8
CONTROLLER_OPERANDS = ("_AB", "_TA3", "_TA0", "_TI0")


def _stop_code(value: int) -> StopCode | int:
    try:
        return StopCode(value)
    except ValueError:
        return value


@dataclass(frozen=True)
class AxisState:  # pylint: disable=too-many-instance-attributes
    """One axis's positions (counts), motion and status, read in a single exchange."""

    reference_position: int
    position: int
    step_count: int
    position_error: int
    velocity: int
    torque: float
    status: AxisStatus
    stop_code: StopCode | int
    motor_off: bool

    @property
    def in_motion(self) -> bool:
        """True while the axis is executing a move or jog"""
        return AxisStatus.IN_MOTION in self.status

    @property
    def forward_limit_active(self) -> bool:
        """True while the forward limit switch is tripped"""
        return AxisStatus.FORWARD_LIMIT_INACTIVE not in self.status

    @property
    def reverse_limit_active(self) -> bool:
        """True while the reverse limit switch is tripped"""
        return AxisStatus.REVERSE_LIMIT_INACTIVE not in self.status


@dataclass(frozen=True)
class ControllerState:
    """Controller-wide safety inputs and amplifier state."""

    abort_input_active: bool
    elo_active: bool
    amplifier_errors: int
    inputs: int

    def input_state(self, number: int) -> bool:
        """Return digital input 1 to 8 as @IN reports it; an unconnected input reads True"""
        return bool(self.inputs >> (number - 1) & 1)


class DMC4000(GalilBase):
    """Controls the axes of a Galil DMC-41x3 or DMC-40x0 controller over gclib, in counts"""

    def __init__(
        self, axes: Sequence[str] = AXES[:4], log: bool = True, logfile: str | None = None
    ) -> None:
        """
        :param axes: axis letters present on the controller, e.g. ABCD for a DMC-4143
        """
        super().__init__(log, logfile)
        for axis in axes:
            if axis not in AXES:
                raise ValueError(f"Axis {axis} does not exist, must be one of {AXES}")
        self.axes = tuple(axes)

    @override
    def _init_commands(self) -> tuple[str, ...]:
        return ()

    @override
    def _set_command(self, channel: Channel, voltage: float) -> str:
        raise NotImplementedError("The DMC-41x3 has no analog outputs")

    @override
    def _get_command(self, channel: Channel) -> str:
        raise NotImplementedError("The DMC-41x3 has no analog outputs")

    def send_commands(self, commands: Iterable[str]) -> bool:
        """
        Send configuration commands in order, stopping at the first failure

        :param commands: raw Galil commands, e.g. ("MTB=1", "ERB=5000")
        """
        with self._lock:
            return all(self._send_command(command) for command in commands)

    def _axis_command(self, axis: str, command: str, value: int | float | None = None) -> bool:
        self._validate_axis(axis)
        suffix = "" if value is None else f"={value}"
        return self._send_command(f"{command}{axis}{suffix}")

    def servo_here(self, axis: str) -> bool:
        """Enable the axis and hold its current position"""
        return self._axis_command(axis, "SH")

    def motor_off(self, axis: str) -> bool:
        """Disable the axis"""
        return self._axis_command(axis, "MO")

    def define_position(self, axis: str, position: int) -> bool:
        """Set the axis's current position, in counts"""
        return self._axis_command(axis, "DP", position)

    def set_motion_profile(
        self, axis: str, speed: int, acceleration: int, deceleration: int | None = None
    ) -> bool:
        """
        Set the speed (counts/s) and acceleration and deceleration (counts/s^2) of moves

        :param deceleration: defaults to the acceleration
        """
        return (
            self._axis_command(axis, "SP", speed)
            and self._axis_command(axis, "AC", acceleration)
            and self._axis_command(axis, "DC", deceleration or acceleration)
        )

    def set_position_limits(self, axis: str, reverse: int, forward: int) -> bool:
        """Set the software position limits in counts, beyond which the controller will not move"""
        if reverse >= forward:
            raise ValueError(f"Reverse limit {reverse} must be below forward limit {forward}")
        return self._axis_command(axis, "BL", reverse) and self._axis_command(axis, "FL", forward)

    def move_absolute(self, axis: str, position: int) -> bool:
        """Start a move to an absolute position, in counts"""
        with self._lock:
            return self._axis_command(axis, "PA", position) and self._axis_command(axis, "BG")

    def move_relative(self, axis: str, distance: int) -> bool:
        """Start a move by a distance, in counts"""
        with self._lock:
            return self._axis_command(axis, "PR", distance) and self._axis_command(axis, "BG")

    def jog(self, axis: str, speed: int) -> bool:
        """Start jogging at a signed speed, in counts/s"""
        with self._lock:
            return self._axis_command(axis, "JG", speed) and self._axis_command(axis, "BG")

    def set_jog_speed(self, axis: str, speed: int) -> bool:
        """Change the speed of a running jog, in counts/s"""
        return self._axis_command(axis, "JG", speed)

    def stop(self, axis: str) -> bool:
        """Decelerate the axis to a stop"""
        return self._axis_command(axis, "ST")

    def abort(self) -> bool:
        """Stop every axis without deceleration, leaving programs running"""
        return self._send_command("AB1")

    def get_axis_state(self, axis: str) -> AxisState | None:
        """Read the axis's positions, velocity, torque, status and stop code"""
        self._validate_axis(axis)
        command = "MG " + ",".join(f"_{operand}{axis}" for operand in AXIS_OPERANDS)
        values = self._query_numbers(command, len(AXIS_OPERANDS))
        if values is None:
            return None
        reference, position, steps, error, velocity, torque, status, stop_code, motor_off = values
        return AxisState(
            reference_position=int(reference),
            position=int(position),
            step_count=int(steps),
            position_error=int(error),
            velocity=int(velocity),
            torque=torque,
            status=AxisStatus(int(status)),
            stop_code=_stop_code(int(stop_code)),
            motor_off=bool(motor_off),
        )

    def get_controller_state(self) -> ControllerState | None:
        """Read the abort and ELO inputs, latched amplifier errors and digital inputs"""
        command = "MG " + ",".join(CONTROLLER_OPERANDS)
        values = self._query_numbers(command, len(CONTROLLER_OPERANDS))
        if values is None:
            return None
        abort_input, elo, amplifier_errors, inputs = values
        return ControllerState(
            abort_input_active=not abort_input,
            elo_active=bool(elo),
            amplifier_errors=int(amplifier_errors),
            inputs=int(inputs),
        )

    def set_variable(self, name: str, value: float) -> bool:
        """Set a program variable"""
        return self._send_command(f"{name}={value}")

    def get_variables(self, names: Sequence[str]) -> list[float] | None:
        """Read program variables in one query"""
        return self._query_numbers("MG " + ",".join(names), len(names))

    def download_program(self, program: str) -> bool:
        """Replace the program in the controller's memory"""
        if self._client is None:
            self.report_error("Cannot download a program before connecting")
            return False
        with self._lock:
            try:
                self._client.set_program(program)
            except gclib.Error as e:
                self.report_error(f"Program download failed: {e}")
                return False
        self.report_info("Program downloaded")
        return True

    def execute_program(self, label: str = "#AUTO", thread: int = 0) -> bool:
        """Start the downloaded program at a label on a thread"""
        return self._send_command(f"XQ{label},{thread}")

    def program_running(self, thread: int = 0) -> bool | None:
        """Return whether a program is running on the thread"""
        line = self._query_number(f"MG _XQ{thread}")
        return None if line is None else line >= 0
