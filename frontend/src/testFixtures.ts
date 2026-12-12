// Shared test fixtures, so a new field on a shared shape is one edit rather than
// one per test file.

import type { BwsState, Capabilities, HeightState, TreadmillState } from "./types";

/** A machine with the actuator and the treadmill, but no balloon hardware. */
export const CAPABILITIES: Capabilities = {
  belt_height: true, body_weight_support: false, treadmill: true,
};

/** The load cells and nothing else: the prototype rigs in the field today. */
export const NO_EXTRAS: Capabilities = {
  belt_height: false, body_weight_support: false, treadmill: false,
};

/** Homed and idle: the normal state before a session. */
export const HEIGHT_READY: HeightState = {
  available: true, backend: "sim", homed: true, moving: false, homing: false, progress: 1,
  seconds_left: 0,
  target_mm: 300, min_mm: 20, max_mm: 750, step_mm: 10,
  can_move: true, locked_by_session: false, last_error: "",
};

/** Fresh from power-on: position unknown until it finds its end stops. */
export const HEIGHT_NOT_HOMED: HeightState = {
  ...HEIGHT_READY, homed: false, target_mm: null, can_move: false,
};

/** A treadmill that is present but not connected: the console's starting state. */
export const NO_TREADMILL: TreadmillState = {
  available: true,
  backend: "ble",
  state: "idle",
  detail: "Not connected",
  device_name: "",
  connected: false,
  has_control: false,
  running: false,
  can_start: false,
  can_stop: false,
  can_change_speed: false,
  safety_key_pulled: false,
  target_speed_kph: null,
  reported_speed_kph: null,
  target_incline_percent: null,
  reported_incline_percent: null,
  limits: {
    min_speed_kph: 1, max_speed_kph: 12, speed_step_kph: 0.1,
    min_incline_percent: 0, max_incline_percent: 15, incline_step_percent: 1,
  },
  session_start_speed_kph: 1,
  last_error: "",
};

/** Connected, in control, belt running at the speed given. */
export function drivingAt(kph: number, incline = 0): TreadmillState {
  return {
    ...NO_TREADMILL,
    state: "ready",
    detail: "Connected to Treadmill",
    device_name: "Treadmill",
    connected: true,
    has_control: true,
    running: true,
    can_start: false,
    can_stop: true,
    can_change_speed: true,
    target_speed_kph: kph,
    reported_speed_kph: kph,
    target_incline_percent: incline,
    reported_incline_percent: incline,
  };
}

/** No pump fitted: every console in the field today. */
export const BWS_ABSENT: BwsState = {
  available: false, state: "unavailable", fault: "", prompt: "", power_percent: 0,
  gauge_psi: null, absolute_psi: null, ambient_psi: null, pressure_fresh: false,
  saturated: false, tared: false, calibrated: false, ceiling_psi: 0.85,
  target_offload: null, settled: false, deck_kg: null, deck_stable: null,
  measured_offload: null, calibration: null, mapping: null,
  commands: { sent: 0, refused: 0, queued: 0 },
};

/** A pump that is fitted, tared and calibrated: the rig after bring-up. */
export const BWS_CALIBRATED: BwsState = {
  ...BWS_ABSENT,
  available: true, state: "idle", power_percent: 0,
  gauge_psi: 0, absolute_psi: 14.7, ambient_psi: 14.7, pressure_fresh: true,
  tared: true, calibrated: true, deck_kg: 99.8, deck_stable: true,
  mapping: {
    slope: 0.0046, intercept: 0.0001, baseline_kg: 99.8, ambient_psi: 14.7,
    created_at: "2026-11-08T09:00:00Z", max_offload_percent: 80.6,
    quality: { r_squared: 0.9999, max_residual_psi: 0.0003,
               max_residual_fraction: 0.001, ok: true, problem: "" },
    points: [
      { offload_percent: 0, gauge_psi: 0, power_percent: 0, deck_kg: 99.8, at_s: 29.5 },
      { offload_percent: 31.1, gauge_psi: 0.1436, power_percent: 36, deck_kg: 68.8, at_s: 47.6 },
      { offload_percent: 55.5, gauge_psi: 0.2558, power_percent: 50, deck_kg: 44.4, at_s: 60.6 },
      { offload_percent: 80.6, gauge_psi: 0.3708, power_percent: 63, deck_kg: 19.4, at_s: 73.5 },
    ],
  },
};
