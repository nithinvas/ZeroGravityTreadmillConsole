// Shapes of what the backend sends. Kept in one file so a renamed field is one edit;
// generating these from the backend's OpenAPI schema is planned (design, section 10).

export type LinkState = "waiting" | "streaming" | "disconnected" | "stopped";

export interface Channel {
  name: "TL" | "TR" | "BR" | "BL";
  last: number | null;
  mean: number | null;
  min: number | null;
  max: number | null;
  std: number | null;
  noise: number | null;
}

export interface StreamWarning {
  code: string;
  message: string;
}

export interface Counters {
  transfers: number;
  bytes: number;
  samples: number;
  short_transfers: number;
  out_of_range: number;
  timeouts: number;
  reconnects: number;
  queue_overflows: number;
}

export interface RecordingStatus {
  id: string;
  label: string;
  started_at: string;
  elapsed_s: number;
  transfers: number;
  segments: number;
}

export interface Snapshot {
  app: { version: string; source: string; nominal_rate_hz: number };
  link: {
    state: LinkState;
    detail: string;
    device: Record<string, string | number | null>;
    segment: number;
    since_s: number;
  };
  stream: {
    rate_hz: number | null;
    packets_per_s: number | null;
    session_rate_hz: number | null;
    elapsed_s: number;
    sample_period_us: number;
    last_data_age_s: number | null;
    max_queue_depth: number;
    counters: Counters;
  };
  channels: Channel[];
  warnings: StreamWarning[];
  recording: RecordingStatus | null;
  calibration: { status: CalibrationState; message: string; method: string | null; in_use: string };
  weight: Weight | null;
  capture_ready: boolean;
  simulator: "walking" | "gait" | "static" | "empty" | null;
  treadmill: TreadmillState;
  /** The patient's wrist band. Missing from consoles older than the band. */
  band?: BandState;
  height: HeightState;
  bws: BwsState;
  capabilities: Capabilities;
  session: SessionLive | null;
}

/**
 * Which parts of the machine this console can actually drive. A session needs
 * the load cells and a calibration; everything here is optional, and some of it
 * does not exist yet. Screens ask this rather than each deciding for itself what
 * is real, so a machine without the balloon hardware is not offered controls for
 * it and is not stopped from running a session either.
 */
export interface Capabilities {
  /** The linear actuator under the deck. Absent on the link-protocol firmware. */
  belt_height: boolean;
  /** The air pump, pressure sensor and balloon. Prototype hardware; false today. */
  body_weight_support: boolean;
  treadmill: boolean;
  band?: boolean;
}

/**
 * The wrist band's latest readings. Each comes with its age: a reading older
 * than two minutes is reported as none.
 */
export interface Vitals {
  registered: boolean;
  connected: boolean;
  /** On a wrist (from skin temperature); null while not connected. */
  worn: boolean | null;
  measuring: boolean;
  /** Worn, but no heart rate or SpO2 for a minute: loose, or the sensor cannot see the skin. */
  no_data?: boolean;
  heart_rate_bpm: number | null;
  heart_rate_age_s: number | null;
  spo2_percent: number | null;
  spo2_age_s: number | null;
  /** Wrist skin temperature, not core body temperature. */
  skin_temp_c: number | null;
  skin_temp_age_s: number | null;
  /** Heart rate every second (the band's exercise mode), during a session. */
  continuous_hr?: boolean;
  /** An SpO2 measurement is running now (about a minute, every 3 minutes in a session). */
  spo2_measuring?: boolean;
  /** Heart rate is paused for SpO2: its last value stands and is not out of date. */
  heart_rate_held?: boolean;
  /** The band saw movement during a measurement in the last 30 s. */
  moving?: boolean;
}

/** The wrist band: one per console, registered on the Service screen. */
export interface BandState extends Vitals {
  available: boolean;
  backend: string | null;
  state: "not_registered" | "idle" | "connecting" | "ready" | "failed";
  detail: string;
  device_name: string;
  address: string | null;
  connected_address: string | null;
  auto_connect: boolean;
  link_lost: boolean;
  /** The link dropped while somebody was wearing the band. */
  lost_while_worn?: boolean;
  retry_in_s: number | null;
  scanning: boolean;
  battery_percent: number | null;
  steps: number | null;
  registered_name?: string;
}

export interface FoundBand {
  name: string;
  address: string;
  rssi: number | null;
  registered: boolean;
  connected: boolean;
}

/** One point the calibration sweep stopped at and recorded. */
export interface OffloadPoint {
  /** Where it actually landed, not the round number it aimed for. */
  offload_percent: number;
  gauge_psi: number;
  /** Triac percentage, which is a phase delay — not a power and not linear. */
  power_percent: number;
  deck_kg: number;
  at_s: number;
}

export interface BwsState {
  /** False unless the console was started with --pump usb on link firmware. */
  available: boolean;
  state: "unavailable" | "idle" | "taring" | "calibrating" | "holding" | "manual" | "fault";
  /** Why the pump was stopped. Latched: it needs re-arming by hand. */
  fault: string;
  /** What to tell the person on the deck right now. */
  prompt: string;
  /** What was last commanded. The board never reports its triac back. */
  power_percent: number;
  /** Chamber pressure above the room. Null until the sensor has been tared. */
  gauge_psi: number | null;
  /** Straight from the sensor, about 14.7 at rest. */
  absolute_psi: number | null;
  ambient_psi: number | null;
  /** The sensor truly updates about four times a second. False means it stopped. */
  pressure_fresh: boolean;
  /** Seconds without a new reading while the pump is in use; null while they arrive. */
  pressure_silent_s?: number | null;
  /** Whether missing readings switch the pump off. False on the rig since 27 Nov 2026. */
  stops_pump_without_pressure?: boolean;
  /** The reading has hit the top of the sensor's range and means nothing. */
  saturated: boolean;
  tared: boolean;
  calibrated: boolean;
  ceiling_psi: number;
  target_offload: number | null;
  settled: boolean;
  deck_kg: number | null;
  deck_stable: boolean | null;
  /** From the load cells, against this session's baseline. The truth, not the target. */
  measured_offload: number | null;
  /**
   * How far a triac command provably got. The board acknowledges nothing, so
   * `sent` means the link took the payload — not that the pump ran. `refused`
   * rising while the pump stays silent means the command never left the host.
   */
  commands: { sent: number; refused?: number; queued?: number };
  calibration: {
    phase: string;
    prompt: string;
    point_index: number;
    points_total: number;
    /** The offloads it will stop at, in order. Absent from older consoles. */
    targets?: number[];
    target_percent: number | null;
    power_percent: number;
    baseline_kg: number | null;
    retries: number;
    error: string;
    elapsed_s: number;
    timings: Record<string, number>;
    recorded: OffloadPoint[];
  } | null;
  mapping: {
    /** psi per percentage point of offload. */
    slope: number;
    intercept: number;
    baseline_kg: number;
    ambient_psi: number;
    created_at: string;
    max_offload_percent: number;
    quality: {
      r_squared: number;
      max_residual_psi: number;
      max_residual_fraction: number;
      ok: boolean;
      problem: string;
    };
    points: OffloadPoint[];
  } | null;
}

export interface HeightState {
  /** False when the console was started with --height none. */
  available: boolean;
  backend: "usb" | "sim" | null;
  /** Until the deck has found its end stops, no absolute height means anything. */
  homed: boolean;
  moving: boolean;
  /** Homing ends at a switch, not after a known distance: no meaningful countdown. */
  homing: boolean;
  /** 0…1 through the current move. A timer, not a measurement. */
  progress: number;
  seconds_left: number;
  /** What the console asked for. The mechanism reports nothing back. */
  target_mm: number | null;
  min_mm: number;
  max_mm: number;
  step_mm: number;
  can_move: boolean;
  locked_by_session: boolean;
  last_error: string;
}

export interface TreadmillLimits {
  min_speed_kph: number;
  max_speed_kph: number;
  speed_step_kph: number;
  min_incline_percent: number;
  max_incline_percent: number;
  incline_step_percent: number;
}

export interface TreadmillState {
  /** False when the console was started with --treadmill none. */
  available: boolean;
  backend: "ble" | "sim" | null;
  state: "idle" | "connecting" | "ready" | "failed";
  detail: string;
  device_name: string;
  connected: boolean;
  has_control: boolean;
  running: boolean;
  can_start: boolean;
  can_stop: boolean;
  /** False while the belt is stopped: it has no speed until Start brings it up. */
  can_change_speed: boolean;
  safety_key_pulled: boolean;
  /** What the console asked for; the belt lags this while the motor ramps. */
  target_speed_kph: number | null;
  reported_speed_kph: number | null;
  target_incline_percent: number | null;
  reported_incline_percent: number | null;
  /** From the treadmill's own sensor, when it has one. */
  heart_rate_bpm?: number | null;
  limits: TreadmillLimits;
  session_start_speed_kph: number;
  last_error: string;
  /** False after an operator's Disconnect: the console then stops reconnecting. */
  auto_connect?: boolean;
  /** A working link dropped by itself. The belt runs on without the console. */
  link_lost?: boolean;
  /** Seconds until the next automatic attempt, while waiting for one. */
  retry_in_s?: number | null;
  scanning?: boolean;
  /** The treadmill this console is pinned to; null means the first one found. */
  address?: string | null;
  connected_address?: string | null;
  /** The name it was chosen under on the Service screen. */
  chosen_name?: string;
}

export interface FoundTreadmill {
  name: string;
  address: string;
  rssi: number | null;
  chosen: boolean;
  connected: boolean;
}

export interface GaitLive {
  state: "idle" | "walking" | "running";
  cadence_spm: number | null;
  step_length_m: number | null;
  stride_length_m: number | null;
  confidence: "high" | "medium" | "low" | "unavailable" | null;
  prompt: string | null;
  steps_total: number;
  steps_accepted: number;
  front_kg: number;
  amplitude_kg: number;
}

/** One foot's timing: medians of its recent strides. */
export interface FootTiming {
  stance_s: number;
  swing_s: number;
  single_support_s: number;
  stride_s: number;
  stance_pct: number;
  n: number;
}

/** Stance, swing and support times, from the per-foot split. Not yet validated. */
export interface GaitTiming {
  available: boolean;
  reason: string | null;
  left?: FootTiming;
  right?: FootTiming;
  double_support_pct?: number;
  running?: boolean;
  stance_ratio?: number;
  stance_shorter?: "left" | "right" | null;
  single_support_ratio?: number;
  single_support_shorter?: "left" | "right" | null;
  swing_ratio?: number;
  swing_shorter?: "left" | "right" | null;
  /** In the saved summary only. */
  strides?: number;
  running_strides?: number;
  validated?: boolean;
}

export interface SessionDetails {
  patient_name: string;
  patient_id: string;
  issue: string;
  tester: string;
  speed_kph: number;
  activity: string;
  body_weight_kg: number | null;
  bws_percent: number | null;
  incline_percent: number | null;
  notes: string;
  /** The surgeon's weight-bearing limit for the operated leg, in kg. */
  weight_bearing_limit_kg?: number | null;
  /** "therapy", the assessment this session is (e.g. "cop-test"), or "game". */
  kind?: string;
  /** A game session: which game, the target share on the right foot, level, length. */
  game?: string | null;
  game_target_right?: number;
  game_level?: number;
  game_duration_s?: number | null;
}

/** A game's live state, as the console reads it (20 times a second on /ws/game). */
export interface GameLive {
  game: string;
  phase: "setup" | "neutral" | "ready" | "playing" | "finished";
  state: "walking" | "standing" | "empty";
  /** Share of the weight on the right foot, 0-1; null with nobody on the deck. */
  share_right: number | null;
  load_kg: number;
  target_right: number;
  band: number;
  in_band: boolean;
  level: number;
  duration_s: number;
  /** 0-1 while the balance point is being taken. */
  neutral_progress: number | null;
  /** The screen's score so far, as last sent: a reloaded screen resumes from it. */
  score?: { coins: number; rocks: number; played_s: number };
  neutral: { ok: boolean; reason?: string; walking?: boolean } | null;
  /** Played standing still (Star reach). */
  standing_game?: boolean;
  balance_set?: boolean;
  /** Star reach: how far the patient comfortably leans each way, m. */
  reach?: {
    left_m: number | null;
    right_m: number | null;
    capturing: "left" | "right" | null;
    progress: number | null;
    reason: string | null;
  } | null;
  result: GameSaved | null;
}

export interface GameInput {
  game: GameLive | null;
  belt_kph: number | null;
  /** False while the board delivers a fraction of its samples. */
  board_ok: boolean;
}

/** A finished game, as saved with the session. */
export interface GameSaved {
  game: string;
  status: string;
  started_at: string | null;
  level: number;
  target_right: number;
  band: number;
  duration_s: number;
  played_s: number;
  coins: number;
  rocks: number;
  on_deck_s: number;
  time_in_band_percent: number | null;
  mean_share_right: number | null;
  median_share_right: number | null;
  /** [second, mean share on the right] for the report's chart. */
  timeline?: [number, number][];
  /** Star reach: how far each way the stars were placed within, m. */
  reach_m?: { left: number | null; right: number | null } | null;
  /** Star reach: stars caught and missed, and mean time to reach, per side. */
  detail?: Record<string, number> | null;
}

/** One earlier game of a patient, for comparison. */
export interface GameHistoryRow {
  session_id: string;
  game: string;
  started_at: string | null;
  level: number;
  target_right: number;
  coins: number;
  rocks: number;
  time_in_band_percent: number | null;
  mean_share_right: number | null;
  played_s: number;
  status: string;
  detail?: Record<string, number> | null;
}

export interface Condition {
  id: number;
  start_s: number;
  /** null while the belt was stopped — the treadmill has no 0 km/h. */
  speed_kph: number | null;
  activity: string;
  bws_percent: number | null;
  incline_percent: number | null;
  note: string;
}

export interface StepRow {
  time_s: number;
  side: "L" | "R";
  step_time_s: number;
  step_length_m: number | null;
  stride_time_s: number | null;
  stride_length_m: number | null;
  speed_kph: number | null;
  confidence: string;
  accepted: boolean;
  transition: boolean;
  running: boolean;
  condition_id: number;
  reasons: string[];
}

export interface SessionLive {
  id: string;
  details: SessionDetails;
  elapsed_s: number;
  condition: Condition;
  conditions: number;
  gait: GaitLive;
  walking_s: number;
  distance_m: number;
  recent_steps: StepRow[];
  /** Whether the console was driving the belt when the session began. */
  belt_controlled?: boolean;
  feet: FeetLive;
  weight_bearing: WeightBearing;
  /** Left / right share of the weight; absent from consoles older than 24 Dec 2026. */
  balance?: BalanceLive;
  /** Stance and swing times; absent from consoles older than December 2026. */
  timing?: GaitTiming;
  /** The Operation page: countdown, energy, belt distance, pain and effort. */
  operation?: OperationLive;
}

export interface Rating {
  t_s: number;
  kind: "pain" | "effort";
  value: number;
  speed_kph: number | null;
  offload_percent: number | null;
  note: string;
}

export interface OperationLive {
  /** The planned time, extended by "+5 min"; null means no countdown. */
  planned_s: number | null;
  /** Seconds the belt has been moving: what the countdown counts. */
  active_s: number;
  /** Belt time with somebody on the deck; distance and energy count only then. */
  walking_s?: number;
  on_deck?: boolean;
  remaining_s: number | null;
  /** Within 10 s of the end: the belt is about to be slowed and stopped. */
  ending_soon: boolean;
  time_up: boolean;
  /** An estimate (ACSM equation, corrected for offload): show with "≈". */
  kcal: number;
  belt_distance_m: number;
  laps: number;
  pace_min_per_km: number | null;
  average_mets: number | null;
  heart_rate_bpm: number | null;
  /** From the wrist band; null when there is none. */
  vitals?: Vitals | null;
  pain: Rating | null;
  pain_baseline: number | null;
  effort: Rating | null;
  ratings: Rating[];
}

/**
 * How much each leg is carrying, against the surgeon's limit.
 *
 * `quality: "combined"` means the two legs could not be separated — the patient
 * has both feet on the deck almost all the time — so only `combined_kg` is
 * given. That is the honest answer, not a failure.
 */
export interface WeightBearing {
  quality: "good" | "fair" | "combined" | "unavailable";
  reason: string;
  left_kg: number | null;
  right_kg: number | null;
  combined_kg: number | null;
  left_pct_bw: number | null;
  right_pct_bw: number | null;
  combined_pct_bw: number | null;
  body_weight_kg: number | null;
  limit_kg: number | null;
  steps: number;
  steps_over: number;
  /** 0–1: how far the load falls between steps. Below 0.25 the legs merge. */
  separation: number;
}

/** One instant of the per-foot decomposition. */
export interface FootSample {
  t: number;
  total: number;
  /** null where the hand-over could not be resolved: the chart draws a gap. */
  left: number | null;
  right: number | null;
  phase: "left" | "right" | "double" | "flight" | "unavailable";
  confidence: number;
}

export interface FeetLive {
  quality: "good" | "fair" | "unusable";
  /** Why it is not good, in words a therapist can act on. */
  reason: string;
  body_weight_kg: number;
  samples: FootSample[];
}

/** The same curves, read back from the session record. */
export interface FeetTrace {
  t: number[];
  left: (number | null)[];
  right: (number | null)[];
  total: number[];
  phase: string[];
}

export interface Spread {
  median: number | null;
  q1: number | null;
  q3: number | null;
}

export interface Block {
  condition: Condition;
  steps_total: number;
  steps_accepted: number;
  transitions: number;
  low_confidence: number;
  unavailable: number;
  running_steps: number;
  cadence_spm: Spread;
  step_length_m: Spread;
  stride_length_m: Spread;
  step_time_s: Spread;
}

export interface WeightBearingSummary extends WeightBearing {
  session: {
    steps: number;
    steps_over: number;
    left_median_kg: number | null;
    right_median_kg: number | null;
    left_max_kg: number | null;
    right_max_kg: number | null;
    combined_max_kg: number | null;
  };
}

export interface OperationSummary {
  kcal: number;
  belt_distance_m: number;
  moving_s: number;
  average_speed_kph: number | null;
  average_mets: number | null;
  planned_s: number | null;
  pain_start: number | null;
  pain_peak: number | null;
  pain_end: number | null;
  effort_peak: number | null;
  ratings: Rating[];
  /** The wrist band over the session; null when it gave nothing. */
  vitals?: VitalsSummary | null;
}

export interface VitalsSummary {
  heart_rate_mean: number | null;
  heart_rate_min: number | null;
  heart_rate_max: number | null;
  /** Measured at rest in the onboarding: the band cannot do it alongside heart rate. */
  resting_spo2_percent: number | null;
  skin_temp_mean: number | null;
  readings: number;
}

/** The share of the weight on each side, live: the Balance panel. */
export interface BalanceLive {
  state: "walking" | "standing" | "empty";
  /** Share on the right over the last window_s, 0-1; null until settled. */
  share_right: number | null;
  /** Its standard deviation over the window, as a share. */
  variation: number | null;
  window_s: number;
  /** More than 5 points off 50 / 50. */
  uneven: boolean;
  /** Walking only, the whole session so far. */
  session_share_right: number | null;
  walking_s: number;
}

export interface BalanceSummary {
  mean_share_right: number;
  sd: number;
  walking_s: number;
}

export interface SessionSummary {
  weight_bearing?: WeightBearingSummary;
  /** Walking only; sessions before 24 Dec 2026 have none. */
  balance?: BalanceSummary | null;
  /** Stance, swing and support times over the session's walking strides. */
  timing?: GaitTiming;
  /** Sessions recorded before 28 Nov 2026 have none. */
  operation?: OperationSummary;
  blocks: Block[];
  steps_total: number;
  steps_accepted: number;
  walking_s: number;
  distance_m: number;
  main_condition_id: number | null;
}

export interface SessionRow {
  id: string;
  started_at: string;
  finished_at: string | null;
  status: string;
  patient_name: string | null;
  patient_id: string | null;
  issue: string | null;
  tester: string | null;
  activity: string | null;
  duration_s: number | null;
  walking_s: number | null;
  distance_m: number | null;
  steps_accepted: number | null;
  conditions: number | null;
  speeds: string | null;
  main_cadence: number | null;
  main_step_length: number | null;
  main_stride_length: number | null;
}

// ---- COP butterfly test -----------------------------------------------------------

/** The walk drawn relative to the patient: x = sideways from the middle of their
 *  own foot lanes, y = front/back from their own average, both in cm. */
export interface CopPlot {
  trace: ([number, number, number] | null)[];
  /** [t, kind, foot landed on, included in the result] */
  steps: [number, "walk" | "jog" | "unclear", "L" | "R", boolean][];
  crossings?: [number, number][];
}

export interface CopKde {
  area50_cm2: number;
  area95_cm2: number;
  half_cm: number;
  grid: number[][];
  points_cm: [number, number][];
}

export interface CopMetrics {
  quality: {
    rate_hz: number; rate_band: "full" | "normal" | "reduced" | "refused";
    strides: number; target: number; enough: boolean;
    steps: Record<string, number>; jog_share: number; belt_known: boolean;
    body_weight_kg: number | null; reason: string;
  };
  load: { left_pct?: number; right_pct?: number; asymmetry_pct?: number; more_on?: string };
  legs: {
    line_left_cm?: number | null; line_right_cm?: number | null; line_is_foot_frame?: boolean;
    line_symmetry_index?: number | null;
    step_time_left_s?: number | null; step_time_right_s?: number | null;
    single_support_left_s?: number | null; single_support_right_s?: number | null;
  };
  crossings: {
    n?: number; lateral_symmetry_cm?: number | null; lateral_sd_cm?: number | null;
    ap_sd_cm?: number | null; step_width_cm?: number | null; outside_lanes?: number;
    kde?: CopKde;
  };
  drift: { available: boolean };
  plot?: CopPlot;
}

export type CopVerdict = "good" | "watch" | "notable" | "unknown";

export interface CopAnswer {
  key: "load" | "legs" | "consistency" | "balance" | "irregular";
  question: string;
  answer: string;
  verdict: CopVerdict;
  basis: string[];
  rule: string;
  sources: string[];
}

export interface CopSource { key: string; title: string; url: string; used_for: string }

export interface CopPart {
  id: number;
  test: number;
  part: number;
  status: "complete" | "too_short";
  ended_because: string;
  speed_kph: number | null;
  offload_pct: number | null;
  started_at: string;
  duration_s: number;
  rate_hz: number;
  metrics: CopMetrics;
  analysis: { answers: CopAnswer[]; notes: string[]; sources: CopSource[]; disclaimer: string };
}

export interface CopPartSummary {
  id: number; test: number; part: number; status: string;
  speed_kph: number | null; offload_pct: number | null; strides: number; duration_s: number;
  verdicts: Record<string, CopVerdict>;
}

export interface CopTestLive {
  test_id: number;
  state: "settling" | "recording" | "done" | "stopped";
  settle_remaining_s: number | null;
  elapsed_s: number | null;
  max_s: number;
  target_strides: number;
  min_strides: number;
  strides: number;
  status: "walking" | "transition" | "jogging" | "unknown" | null;
  jogging: boolean;
  rate_hz: number | null;
  rate_band: string | null;
  speed_kph: number | null;
  plot: CopPlot | null;
  parts: CopPartSummary[];
  result: CopPart | null;
}

export interface SessionReport {
  meta: {
    id: string;
    status: string;
    details: SessionDetails;
    started_at: string;
    finished_at: string | null;
    duration_s: number;
    closing_notes: string;
    conditions: Condition[];
    calibration: Profile;
    device: Record<string, string>;
    gait_engine: { version: string };
    app_version: string;
    /** The deck height this session ran at, when the mechanism reported one. */
    height_mm: number | null;
  };
  summary: SessionSummary | null;
  steps: StepRow[];
  trace: { time_s: number[]; tl_kg: number[]; tr_kg: number[]; br_kg: number[]; bl_kg: number[]; total_kg: number[] };
  feet: FeetTrace;
  /** Saved COP test parts, oldest first (absent from older sessions). */
  cop_tests?: CopPart[];
  /** The comfortable speed test, when this session was one. */
  pace_test?: PaceSaved | null;
  /** The game, when this session was one. */
  game?: GameSaved | null;
}

/** What the comfortable speed test suggests trying next. */
export interface PaceSuggestion {
  kph: number;
  change: "faster" | "slower";
  /** What the walker seems to want, before the step limit and the ceiling. */
  wants_kph: number;
  /** The walker wants more than this test allows. */
  limited: boolean;
}

export interface PaceResult {
  kph: number;
  /** Stopped by the test's ceiling rather than found below it. */
  capped: boolean;
  estimate_kph: number;
  offload_percent: number | null;
  found_at_s: number;
  /** How it was found: the belt held steady or hunted round one speed (automatic), held a match, or bracketed. */
  how?: "steady" | "hunted" | "held" | "bracketed";
}

export interface PaceTestLive {
  state: "waiting" | "warmup" | "finding" | "found";
  limit_kph: number;
  /** The belt follows the walker; false: suggestions only. */
  auto: boolean;
  /** Automatic, paused because the speed was changed by hand. */
  paused: boolean;
  /** Automatic: what the belt is doing now. */
  action: "faster" | "slower" | "holding" | null;
  belt_kph: number | null;
  warmup_s: number;
  steps: number;
  warmup_left_s: number;
  warmup_restarted: boolean;
  /** Just after a speed change: the walker is adjusting, nothing is judged. */
  settling: boolean;
  measured_steps: number;
  needed_steps: number;
  wants_kph: number | null;
  suggestion: PaceSuggestion | null;
  matched_s: number | null;
  match_needed_s: number;
  /** Where the walker is from the middle of the deck, m, forward positive (null: no recent steps). */
  pos_m: number | null;
  /** The still zone, m behind and ahead of the middle: inside it the belt keeps its speed. */
  zone_back_m: number;
  zone_front_m: number;
  /** Automatic, still at the start speed: the walker should step ahead to get going. */
  at_start: boolean;
  /** Automatic: how long the belt has held its speed, toward steady_needed_s. */
  steady_s: number | null;
  steady_needed_s: number;
  result: PaceResult | null;
  warning: { kind: "rails" | "back" | "no_steps"; text: string; todo: string } | null;
  /** This patient's previous result, to compare against. */
  last: { session_id: string; started_at: string | null; kph: number | null; offload_percent: number | null } | null;
  saved: boolean;
}

export interface PaceSaved {
  status: "complete" | "incomplete" | "cancelled";
  mode?: "automatic" | "suggestions";
  started_at: string;
  result: PaceResult | null;
  applies: { t: number; kph: number; from_kph: number | null }[];
  auto_changes?: { t: number; kph: number; from_kph: number | null }[];
  warmup_pos_m: number | null;
}

export type CalibrationState = "ok" | "missing" | "firmware_mismatch";

export interface Weight {
  live_kg: number;
  average_kg: number;
  /** The average, held still while a standing person only sways (0.3 kg band). */
  held_kg?: number;
  std_kg: number;
  stable: boolean;
  cells_kg: [number, number, number, number];
  raw: [number, number, number, number];
  window_s: number;
}

export interface Profile {
  zeros: number[];
  counts_per_kg: number[];
  method: string;
  created_at: string;
  firmware_bcd: string | null;
  known_weight_kg: number | null;
  note: string;
}

export interface DefaultsInfo {
  present: boolean;
  path: string;
  zeros?: number[];
  counts_per_kg?: number[];
  firmware_bcd?: string | null;
  saved_at?: string;
  note?: string;
}

export interface CalibrationInfo {
  status: CalibrationState;
  message: string;
  in_use: "defaults" | "custom" | "none";
  active: Profile | null;
  defaults: DefaultsInfo;
  history: Profile[];
}

export interface Capture {
  means: number[];
  stds: number[];
  samples: number;
  covered_s: number;
  stable: boolean;
}

export interface Solved {
  counts_per_kg: number[];
  kind: "per_cell" | "shared";
  method: string;
}

export interface RecordingMeta {
  id: string;
  label: string;
  started_at: string;
  finished_at: string | null;
  duration_s: number | null;
  transfers: number;
}

