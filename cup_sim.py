"""A deterministic tabletop fixture with wrist force and a local grip controller."""

import math
from dataclasses import dataclass, replace
from random import Random
from statistics import mean

DT = 0.01
GRAVITY = 9.81
LIFT_M = 0.02
PROBE_M = 0.02
TARGET_M = 0.24
MAX_GRIP_N = 24.0
PROBES = {"probe": (PROBE_M, 0.9), "probe_firm": (-PROBE_M, 2.1)}


@dataclass(frozen=True)
class Cup:
    mass_kg: float
    liquid_mass_kg: float = 0.0
    loose_mass_kg: float = 0.0
    friction: float = 0.70


CUPS = {
    "empty": Cup(0.22),
    "half-full": Cup(0.46, liquid_mass_kg=0.24),
    "solid-load": Cup(0.46),
    "loose-object": Cup(0.46, loose_mass_kg=0.24),
    "slippery": Cup(0.46, liquid_mass_kg=0.24, friction=0.28),
}
MATCHED_SCENARIOS = ("half-full", "solid-load", "loose-object")
CONDITIONS = ("reference", "stress")
ANSWERS = {
    "empty": "no_motion_detected",
    "half-full": "liquid_like",
    "solid-load": "no_motion_detected",
    "loose-object": "loose_solid",
    "slippery": "liquid_like",
}


@dataclass(frozen=True)
class Observation:
    id: int
    after: str
    wrist_load_n: float
    estimated_mass_g: int
    lateral_residual_rms_n: float | None
    lateral_force_jump_n: float | None
    slip_events: int
    grip_n: float


class CupDropped(Exception):
    pass


def simulation_rng(seed: int, stream: str) -> Random:
    """Keep signed case seeds and calibration/evaluation namespaces distinct."""
    if stream not in {"evaluation", "calibration"}:
        raise ValueError(f"Unknown simulator stream: {stream}")
    return Random(f"touch-to-act:v2:{stream}:{seed}")


class TabletopSim:
    def __init__(self, cup: Cup, seed: int, condition: str = "reference", *, stream: str = "evaluation"):
        if condition not in CONDITIONS:
            raise ValueError(f"Unknown simulator condition: {condition}")
        rng = simulation_rng(seed, stream)
        self.cup = replace(cup, mass_kg=cup.mass_kg + rng.uniform(-0.025, 0.025))
        self.noise_phase = rng.uniform(0, math.tau)
        self.noise_n = rng.uniform(0.003, 0.014)
        self.liquid_omega = rng.uniform(8.0, 10.0)
        self.liquid_damping = rng.uniform(0.16, 0.26)
        self.rolling_resistance = rng.uniform(0.96, 1.08)
        self.track_half_width_m = rng.uniform(0.004, 0.007)
        self.vertical_noise_n = 0.009
        if condition == "stress":
            # Share test conditions across the hidden contents for each seed.
            payload_scale = rng.uniform(0.35, 1.25)
            self.cup = replace(
                self.cup,
                mass_kg=self.cup.mass_kg * rng.uniform(0.85, 1.25),
                liquid_mass_kg=self.cup.liquid_mass_kg * payload_scale,
                loose_mass_kg=self.cup.loose_mass_kg * payload_scale,
                friction=self.cup.friction * rng.uniform(0.40, 1.0),
            )
            self.noise_n = rng.uniform(0.006, 0.065)
            self.vertical_noise_n = rng.uniform(0.009, 0.045)
            self.liquid_damping = rng.uniform(0.20, 1.30)
            self.rolling_resistance = rng.uniform(0.55, 1.80)
        self.steps = 0
        self.grip_n = 8.0
        self.slip_events = 0
        self.slip_distance_m = 0.0
        self.slipping = False
        self.angle_rad = 0.0
        self.angular_speed = 0.0
        self.peak_angle_deg = 0.0
        self.spill = False
        self.ball_position_m = 0.0
        self.ball_speed_mps = 0.0

    def liquid_force(self, lateral_accel: float) -> float:
        omega = self.liquid_omega
        angular_accel = -omega**2 * (self.angle_rad + lateral_accel / GRAVITY)
        angular_accel -= 2 * self.liquid_damping * omega * self.angular_speed
        self.angular_speed += angular_accel * DT
        self.angle_rad += self.angular_speed * DT
        angle_deg = abs(math.degrees(self.angle_rad))
        self.peak_angle_deg = max(self.peak_angle_deg, angle_deg)
        self.spill |= angle_deg >= 12
        return self.cup.liquid_mass_kg * GRAVITY / omega**2 * angular_accel

    def loose_force(self, lateral_accel: float) -> float:
        old_speed = self.ball_speed_mps
        drive = -lateral_accel
        resistance = self.rolling_resistance
        if not old_speed and abs(drive) <= resistance:
            return 0.0
        speed = old_speed + (drive - math.copysign(resistance, old_speed or drive)) * DT
        if old_speed * speed < 0 and abs(drive) <= resistance:
            speed = 0.0
        position = self.ball_position_m + speed * DT
        if abs(position) >= self.track_half_width_m:
            position = math.copysign(self.track_half_width_m, position)
            speed *= -0.25
        self.ball_position_m = position
        self.ball_speed_mps = speed
        return self.cup.loose_mass_kg * (speed - old_speed) / DT

    def sample(self, lateral_accel: float = 0.0, vertical_accel: float = 0.0) -> tuple[float, float]:
        self.steps += 1
        mass = self.cup.mass_kg
        wrist_load = mass * (GRAVITY + vertical_accel)
        lateral_force = mass * lateral_accel
        if self.cup.liquid_mass_kg:
            lateral_force += self.liquid_force(lateral_accel)
        if self.cup.loose_mass_kg:
            lateral_force += self.loose_force(lateral_accel)

        # The simulator generates a slip cue. The local controller responds in bounded increments.
        grip_deficit = math.hypot(wrist_load, lateral_force) - self.grip_n * self.cup.friction
        if grip_deficit > 0:
            self.slip_events += int(not self.slipping)
            self.slip_distance_m += 0.035 * grip_deficit * DT
            self.grip_n = min(MAX_GRIP_N, self.grip_n + 120.0 * DT)
            if self.slip_distance_m >= 0.015:
                raise CupDropped
        self.slipping = grip_deficit > 0

        vertical_noise = self.vertical_noise_n * math.sin(self.steps * 0.71 + self.noise_phase)
        lateral_noise = self.noise_n * math.sin(self.steps * 1.13 + self.noise_phase)
        return wrist_load + vertical_noise, lateral_force + lateral_noise

    def move(self, distance_m: float, accel_limit: float, *, vertical: bool = False) -> float:
        """Move rest-to-rest and measure the largest force jump within a constant-acceleration phase."""
        if not distance_m:
            return 0.0
        half_steps = math.ceil(math.sqrt(abs(distance_m) / accel_limit) / DT)
        accel = distance_m / (half_steps * DT) ** 2
        peak_jump = 0.0
        for direction in (1, -1):
            previous = None
            for _ in range(half_steps):
                if vertical:
                    _, lateral = self.sample(vertical_accel=direction * accel)
                else:
                    _, lateral = self.sample(lateral_accel=direction * accel)
                if previous is not None:
                    peak_jump = max(peak_jump, abs(lateral - previous))
                previous = lateral
        return peak_jump

    def observe(self, index: int, after: str, *, force_jump_n: float | None = None) -> Observation:
        # After the command stops, lateral force measures the remaining oscillation and sensor noise.
        samples = [self.sample() for _ in range(50)]
        wrist_load = mean(vertical for vertical, _ in samples)
        residual_rms = math.sqrt(mean(lateral**2 for _, lateral in samples))
        return Observation(
            id=index,
            after=after,
            wrist_load_n=round(wrist_load, 3),
            estimated_mass_g=round(1000 * wrist_load / GRAVITY),
            lateral_residual_rms_n=round(residual_rms, 4) if force_jump_n is not None else None,
            lateral_force_jump_n=round(force_jump_n, 4) if force_jump_n is not None else None,
            slip_events=self.slip_events,
            grip_n=round(self.grip_n, 2),
        )

