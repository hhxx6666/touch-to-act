"""Answer what moves inside a cup by choosing and interpreting simulated tactile probes."""

import argparse
import importlib.metadata
import json
import math
import os
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from statistics import mean, pstdev
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from cup_sim import (
    ANSWERS,
    CONDITIONS,
    CUPS,
    DT,
    LIFT_M,
    MATCHED_SCENARIOS,
    PROBES,
    TARGET_M,
    CupDropped,
    Observation,
    TabletopSim,
)


def _read_version() -> str:
    pyproject = Path(__file__).resolve().with_name("pyproject.toml")
    if pyproject.is_file():
        text = pyproject.read_text(encoding="utf-8")
        match = re.search(r'(?m)^version\s*=\s*"([^"]+)"', text)
        if match:
            return match.group(1)
    try:
        return importlib.metadata.version("touch-to-act")
    except importlib.metadata.PackageNotFoundError:
        return "0.0.0"


__version__ = _read_version()
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
QUESTION = "What is moving inside the cup, and how should it be handled?"
ANSWER_TEXT = {
    "liquid_like": "The force pattern is consistent with sloshing liquid.",
    "loose_solid": "The force pattern is consistent with a loose solid striking the cup.",
    "no_motion_detected": "The probes detected no internal motion.",
    "uncertain": "The observations do not establish what is moving inside.",
}
TERMINAL_ACTIONS = ("carry", "carry_slow", "set_down")
PROTOCOLS = {"no_probe": (), "one_probe": ("probe",), "fixed": tuple(PROBES), "active": ()}


@dataclass(frozen=True)
class Decision:
    action: str
    answer: str
    evidence: tuple[int, ...]
    reason: str


class PlannerError(Exception):
    pass


Planner = Callable[[tuple[Observation, ...], tuple[str, ...]], Decision]


def rules_planner(history: tuple[Observation, ...], allowed: tuple[str, ...]) -> Decision:
    obs = history[-1]
    rms, jump = obs.lateral_residual_rms_n, obs.lateral_force_jump_n
    evidence = (obs.id,)
    if rms is None or jump is None:
        if "probe" in allowed:
            return Decision("probe", "uncertain", evidence, "Weight alone gives no motion evidence.")
    elif jump >= 0.22:
        return Decision("carry_slow", "loose_solid", evidence, "A sharp force jump suggests an impact.")
    elif rms >= 0.06 and jump < 0.10:
        return Decision("carry_slow", "liquid_like", evidence, "Residual force persists without a sharp impact.")
    elif "probe_firm" in allowed:
        return Decision("probe_firm", "uncertain", evidence, "A quiet weak probe can miss a loose solid.")
    elif obs.after == "probe_firm" and rms <= 0.025 and jump <= 0.05:
        action = "carry_slow" if obs.slip_events else "carry"
        return Decision(action, "no_motion_detected", evidence, "Both force features remain near the sensor floor.")
    return Decision("set_down", "uncertain", evidence, "The available readings are insufficient.")


def baseline_planner(_history: tuple[Observation, ...], allowed: tuple[str, ...]) -> Decision:
    action = "probe" if "probe" in allowed else "carry"
    return Decision(action, "uncertain", (), "Fixed-action transport baseline.")


def bayes_planner(calibration_seed: int) -> Planner:
    samples = {}
    for seed in range(calibration_seed, calibration_seed + 32):
        for scenario in MATCHED_SCENARIOS:
            row = run_trial(scenario, rules_planner, seed=seed, protocol="fixed", stream="calibration")
            for obs in row["observations"][1:]:
                sample = (obs["lateral_residual_rms_n"], obs["lateral_force_jump_n"])
                samples.setdefault((obs["after"], row["ground_truth"]), []).append(sample)
    models = {}
    for (action, answer), rows in samples.items():
        models.setdefault(action, {})[answer] = [
            (mean(values), max(0.012, pstdev(values))) for values in zip(*rows)
        ]

    def decide(history: tuple[Observation, ...], allowed: tuple[str, ...]) -> Decision:
        obs = history[-1]
        evidence = (obs.id,)
        if obs.after == "lift":
            action = "probe" if "probe" in allowed else "set_down"
            return Decision(action, "uncertain", evidence, "Weight gives no motion features.")
        values = (obs.lateral_residual_rms_n, obs.lateral_force_jump_n)
        likelihoods = {}
        in_range = {}
        for answer, parameters in models[obs.after].items():
            deviations = [(value - center) / scale for value, (center, scale) in zip(values, parameters)]
            likelihoods[answer] = sum(-0.5 * z**2 - math.log(scale)
                                      for z, (_, scale) in zip(deviations, parameters))
            in_range[answer] = all(abs(z) <= 3 for z in deviations)
        answer = max(likelihoods, key=likelihoods.get)
        confidence = 1 / sum(math.exp(score - likelihoods[answer]) for score in likelihoods.values())
        quiet_weak_probe = obs.after == "probe" and answer == "no_motion_detected"
        if confidence >= 0.95 and in_range[answer] and not quiet_weak_probe:
            action = "carry" if answer == "no_motion_detected" and not obs.slip_events else "carry_slow"
            return Decision(action, answer, evidence, f"Calibrated force-feature posterior {confidence:.2f}.")
        action = "probe_firm" if "probe_firm" in allowed else "set_down"
        return Decision(action, "uncertain", evidence, "The calibrated features did not establish a class.")

    return decide


def openai_responses_url(base_url: str | None = None) -> str:
    raw = (base_url if base_url is not None else os.getenv("OPENAI_BASE_URL", "")).strip()
    base = (raw or DEFAULT_OPENAI_BASE_URL).rstrip("/")
    if base.lower().endswith("/responses"):
        base = base[: -len("/responses")].rstrip("/")
    parsed = urlsplit(base)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("OPENAI_BASE_URL must be an http or https URL")
    return f"{base}/responses"


def openai_planner(api_key: str, model: str, base_url: str | None = None) -> Planner:
    endpoint = openai_responses_url(base_url)
    instructions = (
        "Interpret an opaque cup in a simplified wrist-force simulator. No image or true contents "
        "are supplied. Weight can be identical for different contents. The lateral residual RMS is "
        "measured for half a second after the cup stops. The lateral force jump is the largest "
        "sample-to-sample change during a constant-acceleration phase, excluding command reversals. "
        "Sustained smooth force can indicate liquid slosh. A brief sharp force jump can indicate a "
        "loose solid impacting the cup. Small values can be sensor noise. A weak sideways probe "
        "might not overcome rolling resistance. The firmer return probe can resolve that ambiguity. "
        "Select a useful next probe if evidence is missing and one is available. Otherwise answer "
        "using the observed evidence and choose a handling action. Use carry_slow for detected "
        "motion or slip, carry for a stable cup and set_down if evidence is insufficient. "
        "Use only an allowed action. Use uncertain while probing or when the data is insufficient. "
        "Cite the observation IDs supporting the choice. Keep reason to one short sentence."
    )

    def choose(history: tuple[Observation, ...], allowed: tuple[str, ...]) -> Decision:
        schema = {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": list(allowed)},
                "answer": {"type": "string", "enum": list(ANSWER_TEXT)},
                "evidence": {"type": "array", "items": {"type": "integer", "enum": [o.id for o in history]}},
                "reason": {"type": "string"},
            },
            "required": ["action", "answer", "evidence", "reason"],
            "additionalProperties": False,
        }
        payload = {
            "model": model,
            "instructions": instructions,
            "input": json.dumps({
                "question": QUESTION,
                "observations": [asdict(obs) for obs in history],
                "allowed_actions": allowed,
            }),
            "store": False,
            "max_output_tokens": 800,
            "text": {"format": {"type": "json_schema", "name": "cup_decision", "strict": True, "schema": schema}},
        }
        request = Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        request.add_unredirected_header("Authorization", f"Bearer {api_key}")
        try:
            with urlopen(request, timeout=25) as response:
                data = json.load(response)
        except HTTPError as exc:
            exc.close()
            raise PlannerError(f"OpenAI HTTP {exc.code}") from exc
        except (OSError, ValueError) as exc:
            raise PlannerError("OpenAI request failed or returned invalid JSON") from exc

        try:
            if data["status"] != "completed":
                raise PlannerError("OpenAI response did not complete")
            pieces = [
                part["text"]
                for item in data["output"] if item["type"] == "message"
                for part in item["content"] if part["type"] == "output_text"
            ]
            decision = json.loads("".join(pieces))
            if not isinstance(decision["evidence"], list):
                raise PlannerError("OpenAI evidence must be an array")
            return Decision(decision["action"], decision["answer"], tuple(decision["evidence"]), decision["reason"])
        except (KeyError, TypeError, ValueError) as exc:
            raise PlannerError("OpenAI response did not contain a valid decision") from exc

    return choose


def choose_action(planner: Planner, history: list[Observation], allowed: tuple[str, ...]) -> Decision:
    decision = planner(tuple(history), allowed)
    if (not isinstance(decision, Decision) or decision.action not in allowed
            or not isinstance(decision.answer, str) or decision.answer not in ANSWER_TEXT):
        raise PlannerError("planner returned an invalid action or answer")
    if not isinstance(decision.reason, str) or not decision.reason.strip() or len(decision.reason) > 600:
        raise PlannerError("planner returned an invalid reason")
    ids = {obs.id for obs in history}
    if not isinstance(decision.evidence, tuple) or any(
        type(ref) is not int or ref not in ids for ref in decision.evidence
    ):
        raise PlannerError("planner cited a nonexistent observation")
    if decision.answer != "uncertain" and (
        decision.action in PROBES or not any(obs.id in decision.evidence and obs.after in PROBES for obs in history)
    ):
        raise PlannerError("a definite answer requires probe evidence and a terminal action")
    return decision


def lift(sim: TabletopSim) -> Observation:
    sim.move(LIFT_M, 0.35, vertical=True)
    return sim.observe(1, "lift")


def take_probe(sim: TabletopSim, history: list[Observation], action: str) -> float:
    distance, accel = PROBES[action]
    jump = sim.move(distance, accel)
    history.append(sim.observe(len(history) + 1, action, force_jump_n=jump))
    return distance


def run_trial(scenario: str, planner: Planner, *, seed: int, protocol: str, condition: str = "reference",
              stream: str = "evaluation") -> dict:
    sim = TabletopSim(CUPS[scenario], seed, condition, stream=stream)
    history: list[Observation] = []
    trace = []
    position_m = 0.0
    carry_peak_deg = None
    decision = Decision("set_down", "uncertain", (), "No final decision.")
    status, phase = "set_down", "lift"
    pending_probes = iter(PROTOCOLS[protocol])
    planner_queries = 0

    try:
        history.append(lift(sim))
        while True:
            forced = next(pending_probes, None)
            if forced:
                decision = Decision(forced, "uncertain", (), "Fixed by the comparison protocol.")
                allowed = (forced,)
                origin = "protocol"
            else:
                next_probe = {"lift": ("probe",), "probe": ("probe_firm",)}.get(history[-1].after, ())
                allowed = (*next_probe, *TERMINAL_ACTIONS) if protocol == "active" else TERMINAL_ACTIONS
                origin = "planner"
                planner_queries += 1
                try:
                    decision = choose_action(planner, history, allowed)
                except PlannerError as exc:
                    decision = Decision("set_down", "uncertain", (), str(exc))
                    origin = "fallback"
                    status = "planner_error"
            trace.append({
                "observation_id": history[-1].id, "allowed_actions": allowed, "origin": origin, **asdict(decision),
            })
            if decision.action not in PROBES:
                break
            phase = decision.action
            position_m += take_probe(sim, history, decision.action)

        if decision.action in ("carry", "carry_slow"):
            phase = "carry"
            peak_before_carry = sim.peak_angle_deg
            sim.peak_angle_deg = abs(math.degrees(sim.angle_rad))
            try:
                sim.move(TARGET_M - position_m, 1.6 if decision.action == "carry" else 0.45)
                for _ in range(50):
                    sim.sample()
            finally:
                carry_peak_deg = round(sim.peak_angle_deg, 2)
                sim.peak_angle_deg = max(peak_before_carry, sim.peak_angle_deg)
        phase = "lower"
        sim.move(-LIFT_M, 0.35, vertical=True)
        if decision.action in ("carry", "carry_slow"):
            status = "delivered"
    except CupDropped:
        trace.append({"event": "cup_dropped", "phase": phase})
        status = "dropped"

    answer = decision.answer
    correct = answer == ANSWERS[scenario]
    return {
        "scenario": scenario, "seed": seed, "stream": stream, "protocol": protocol, "question": QUESTION,
        "condition": condition,
        "simulation": {"mass_kg": sim.cup.mass_kg, "liquid_mass_kg": sim.cup.liquid_mass_kg,
                       "loose_mass_kg": sim.cup.loose_mass_kg, "grip_friction": sim.cup.friction,
                       "liquid_damping": sim.liquid_damping, "rolling_resistance_mps2": sim.rolling_resistance,
                       "lateral_noise_amplitude_n": sim.noise_n, "vertical_noise_amplitude_n": sim.vertical_noise_n},
        "answer": answer, "answer_text": ANSWER_TEXT[answer], "evidence": decision.evidence,
        "ground_truth": ANSWERS[scenario], "correct": correct, "status": status,
        "success": status == "delivered" and not sim.spill,
        "simulated_spill": sim.spill, "peak_slosh_deg": round(sim.peak_angle_deg, 2),
        "carry_peak_slosh_deg": carry_peak_deg, "slip_events": sim.slip_events,
        "final_grip_n": round(sim.grip_n, 2), "simulated_seconds": round(sim.steps * DT, 2),
        "planner_queries": planner_queries,
        "probe_count": sum(event.get("action") in PROBES for event in trace),
        "observations": [asdict(obs) for obs in history], "trace": trace,
    }


def replay(planner: Planner, seed: int) -> dict:
    liquid_sim = TabletopSim(CUPS["half-full"], seed)
    loose_sim = TabletopSim(CUPS["loose-object"], seed)
    liquid, loose = [lift(liquid_sim)], [lift(loose_sim)]
    take_probe(liquid_sim, liquid, "probe")
    take_probe(loose_sim, loose, "probe")
    if liquid[0] != loose[0]:
        raise ValueError("Replay requires an identical initial observation")
    allowed = ("probe_firm", *TERMINAL_ACTIONS)
    control = choose_action(planner, liquid, allowed)
    swapped = choose_action(planner, [liquid[0], loose[1]], allowed)
    return {
        "seed": seed, "shared_observation": asdict(liquid[0]),
        "branches": [
            {"feedback_from": "half-full", "feedback": asdict(liquid[1]), "decision": asdict(control)},
            {"feedback_from": "loose-object", "feedback": asdict(loose[1]), "decision": asdict(swapped)},
        ],
        "next_action_changed": control.action != swapped.action,
    }


def benchmark(planner: Planner, seed: int, trials: int, condition: str = "reference") -> dict:
    if trials < 1:
        raise ValueError("Benchmark requires at least one seed.")
    results = [
        run_trial(scenario, planner, seed=current, protocol=protocol, condition=condition)
        for current in range(seed, seed + trials)
        for scenario in MATCHED_SCENARIOS
        for protocol in PROTOCOLS
    ]
    summary = {}
    for protocol in PROTOCOLS:
        rows = [row for row in results if row["protocol"] == protocol]
        handling_failures = sum(row["simulated_spill"] or row["status"] in {"dropped", "planner_error"} for row in rows)
        summary[protocol] = {
            "n": len(rows), "correct": sum(row["correct"] for row in rows),
            "accuracy": sum(row["correct"] for row in rows) / len(rows),
            "abstained": sum(row["answer"] == "uncertain" for row in rows),
            "mean_probes": round(mean(row["probe_count"] for row in rows), 3),
            "spill_free_deliveries": sum(row["success"] for row in rows),
            "spills": sum(row["simulated_spill"] for row in rows),
            "drops": sum(row["status"] == "dropped" for row in rows),
            "planner_errors": sum(row["status"] == "planner_error" for row in rows),
            "handling_failures": handling_failures,
            "handling_failure_rate": handling_failures / len(rows),
        }
    return {"evidence": "simulation", "condition": condition, "seed": seed, "seed_count": trials,
            "stream": "evaluation", "seed_scheme": "touch-to-act:v2",
            "summary": summary, "trials": results}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--scenario", choices=CUPS, default="half-full")
    parser.add_argument("--planner", choices=("rules", "baseline", "bayes", "openai"), default="rules")
    parser.add_argument("--protocol", choices=PROTOCOLS, default="active")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--benchmark", action="store_true", help="compare four protocols on matched cups")
    mode.add_argument("--replay", action="store_true", help="replace only the weak-probe reading and compare next actions")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--condition", choices=CONDITIONS, default="reference")
    parser.add_argument("--trials", type=int, help="number of matched seeds for --benchmark")
    parser.add_argument("--details", action="store_true", help="include all benchmark traces")
    parser.add_argument("--model", default=os.getenv("OPENAI_MODEL") or "gpt-5.4-mini")
    args = parser.parse_args()
    if args.trials is not None and (not args.benchmark or args.trials < 1):
        parser.error("--trials requires --benchmark and must be positive")
    if args.details and not args.benchmark:
        parser.error("--details requires --benchmark")
    if args.replay and args.condition != "reference":
        parser.error("--replay uses the reference condition")
    planner_details = {}
    if args.planner == "openai":
        api_key = os.getenv("OPENAI_API_KEY", "").strip()
        if not api_key:
            parser.error("--planner openai requires OPENAI_API_KEY")
        try:
            planner = openai_planner(api_key, args.model, os.getenv("OPENAI_BASE_URL"))
        except ValueError as exc:
            parser.error(str(exc))
        planner_details["model"] = args.model
    elif args.planner == "bayes":
        calibration_seed = args.seed - 32
        planner = bayes_planner(calibration_seed)
        planner_details["calibration_seeds"] = [calibration_seed, args.seed - 1]
        planner_details["calibration_stream"] = "calibration"
    else:
        planner = {"rules": rules_planner, "baseline": baseline_planner}[args.planner]

    if args.replay:
        try:
            result = replay(planner, args.seed)
        except (PlannerError, CupDropped) as exc:
            print(json.dumps({"planner": args.planner, "error": str(exc) or "Cup dropped during the probe."}))
            return 1
        exit_code = 0
    elif args.benchmark:
        result = benchmark(planner, args.seed, args.trials or (1 if args.planner == "openai" else 12), args.condition)
        exit_code = int(any(row["planner_errors"] for row in result["summary"].values()))
        if not args.details:
            del result["trials"]
    else:
        result = run_trial(args.scenario, planner, seed=args.seed, protocol=args.protocol, condition=args.condition)
        exit_code = int(result["status"] in ("dropped", "planner_error") or result["simulated_spill"])

    print(json.dumps({"planner": args.planner, **planner_details, **result}, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())

