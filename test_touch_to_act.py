import io
import json
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from cup_sim import simulation_rng
from touch_to_act import (
    DEFAULT_OPENAI_BASE_URL,
    Decision,
    __version__,
    bayes_planner,
    benchmark,
    openai_planner,
    openai_responses_url,
    replay,
    rules_planner,
    run_trial,
)


def json_response(decision):
    return io.StringIO(json.dumps({
        "status": "completed",
        "output": [{"type": "message", "content": [
            {"type": "output_text", "text": json.dumps(decision)},
        ]}],
    }))


class ExperimentTests(unittest.TestCase):
    def test_matched_cups_require_different_next_actions(self):
        results = [run_trial(name, rules_planner, seed=7, protocol="active")
                   for name in ("half-full", "solid-load", "loose-object")]
        liquid, fixed, loose = results
        self.assertTrue(all(result["correct"] and result["success"] for result in results))
        self.assertEqual(liquid["observations"][0], fixed["observations"][0])
        self.assertEqual(fixed["observations"][0], loose["observations"][0])
        self.assertEqual(fixed["observations"][1], loose["observations"][1])
        self.assertEqual([row["trace"][1]["action"] for row in results],
                         ["carry_slow", "probe_firm", "probe_firm"])
        self.assertEqual([row["evidence"] for row in results], [(2,), (3,), (3,)])

    def test_replay_swaps_only_probe_feedback(self):
        inputs = []

        def recording(history, allowed):
            inputs.append((history, allowed))
            return rules_planner(history, allowed)

        result = replay(recording, seed=3)
        self.assertTrue(result["next_action_changed"])
        self.assertEqual(inputs[0][1], inputs[1][1])
        self.assertEqual(inputs[0][0][0], inputs[1][0][0])
        self.assertNotEqual(inputs[0][0][1], inputs[1][0][1])

    def test_benchmark_controls_probe_budget(self):
        summary = benchmark(rules_planner, seed=0, trials=12)["summary"]
        self.assertEqual(summary["no_probe"]["abstained"], 36)
        self.assertEqual(summary["one_probe"]["correct"], 12)
        self.assertEqual(summary["fixed"]["correct"], summary["active"]["correct"])
        self.assertEqual(summary["active"]["correct"], 36)
        self.assertLess(summary["active"]["mean_probes"], summary["fixed"]["mean_probes"])

    def test_stress_cases_still_match_weight_and_vary_reproducibly(self):
        planner = bayes_planner(-32)
        stress = benchmark(planner, seed=0, trials=12, condition="stress")
        self.assertEqual(stress, benchmark(planner, seed=0, trials=12, condition="stress"))
        reference = benchmark(planner, seed=0, trials=12)
        rows = [row for row in stress["trials"] if row["seed"] == 0 and row["protocol"] == "active"]
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(row["observations"][0] == rows[0]["observations"][0] for row in rows))
        self.assertNotEqual(stress["trials"][0]["simulation"], reference["trials"][0]["simulation"])
        self.assertLess(stress["summary"]["active"]["accuracy"], reference["summary"]["active"]["accuracy"])
        self.assertGreater(stress["summary"]["active"]["abstained"], 0)

    def test_signed_seeds_split_calibration_and_share_evaluation_inputs(self):
        states = {simulation_rng(seed, stream).getstate()
                  for seed in (-1, 0, 1) for stream in ("calibration", "evaluation")}
        self.assertEqual(len(states), 6)
        planner = bayes_planner(-32)
        for condition in ("reference", "stress"):
            rules = benchmark(rules_planner, seed=-1, trials=3, condition=condition)
            bayes = benchmark(planner, seed=-1, trials=3, condition=condition)
            for a, b in zip(rules["trials"], bayes["trials"]):
                self.assertEqual(a["simulation"], b["simulation"])
                self.assertEqual(a["observations"][:1], b["observations"][:1])

    def test_openai_request_is_blind_and_two_feedback_rounds_execute(self):
        calls = []
        choices = iter([
            {"action": "probe", "answer": "uncertain", "evidence": [1], "reason": "Measure motion."},
            {"action": "probe_firm", "answer": "uncertain", "evidence": [2], "reason": "Measure impact."},
            {"action": "carry_slow", "answer": "loose_solid", "evidence": [3], "reason": "Sharp force jump."},
        ])

        def respond(request, *, timeout):
            self.assertEqual(request.full_url, "https://api.openai.com/v1/responses")
            payload = json.loads(request.data)
            self.assertFalse(payload["store"])
            arguments = json.loads(payload["input"])
            self.assertEqual(set(arguments), {"question", "observations", "allowed_actions"})
            self.assertEqual(
                payload["text"]["format"]["schema"]["properties"]["action"]["enum"],
                arguments["allowed_actions"],
            )
            calls.append(arguments)
            return json_response(next(choices))

        with patch("touch_to_act.urlopen", side_effect=respond):
            result = run_trial("loose-object", openai_planner("test-key", "test-model"), seed=0, protocol="active")
        self.assertTrue(result["success"] and result["correct"])
        self.assertEqual([len(call["observations"]) for call in calls], [1, 2, 3])
        self.assertIsNone(calls[0]["observations"][0]["lateral_force_jump_n"])
        self.assertEqual(calls[2]["observations"][-1]["after"], "probe_firm")

    def test_invalid_model_responses_set_the_cup_down(self):
        invalid = [
            {"action": "carry", "answer": [], "evidence": [1], "reason": "Malformed."},
            {"action": "carry", "answer": "liquid_like", "evidence": [2], "reason": "Made-up evidence."},
            {"action": "carry", "answer": "liquid_like", "evidence": [1], "reason": "Lift only."},
        ]
        for reply in invalid:
            with self.subTest(reply=reply), patch("touch_to_act.urlopen", return_value=json_response(reply)):
                result = run_trial("half-full", openai_planner("test-key", "test-model"), seed=0, protocol="active")
                self.assertEqual(result["status"], "planner_error")
                self.assertEqual(result["trace"][-1]["action"], "set_down")
                self.assertEqual(result["answer"], "uncertain")

    def test_network_failure_sets_the_cup_down(self):
        with patch("touch_to_act.urlopen", side_effect=TimeoutError):
            result = run_trial("half-full", openai_planner("test-key", "test-model"), seed=0, protocol="active")
        self.assertEqual(result["status"], "planner_error")
        self.assertEqual(result["trace"][-1]["origin"], "fallback")

    def test_offline_planner_can_abstain_without_executing_transport(self):
        def abstain(_history, _allowed):
            return Decision("set_down", "uncertain", (), "Insufficient evidence.")

        result = run_trial("half-full", abstain, seed=0, protocol="active")
        self.assertEqual(result["status"], "set_down")
        self.assertFalse(result["correct"] or result["success"])
        self.assertIsNone(result["carry_peak_slosh_deg"])

    def test_version_matches_pyproject(self):
        pyproject = Path(__file__).resolve().with_name("pyproject.toml").read_text(encoding="utf-8")
        match = re.search(r'(?m)^version\s*=\s*"([^"]+)"', pyproject)
        self.assertIsNotNone(match)
        self.assertEqual(__version__, match.group(1))

    def test_openai_base_url_normalization_and_override(self):
        self.assertEqual(openai_responses_url(None), f"{DEFAULT_OPENAI_BASE_URL}/responses")
        self.assertEqual(openai_responses_url("   "), f"{DEFAULT_OPENAI_BASE_URL}/responses")
        self.assertEqual(
            openai_responses_url("https://proxy.example/openai/v1///"),
            "https://proxy.example/openai/v1/responses",
        )
        self.assertEqual(
            openai_responses_url("https://proxy.example/openai/v1/responses"),
            "https://proxy.example/openai/v1/responses",
        )
        self.assertEqual(
            openai_responses_url("https://proxy.example/openai/v1/responses/"),
            "https://proxy.example/openai/v1/responses",
        )
        with self.assertRaises(ValueError):
            openai_responses_url("file:///tmp/responses")

        urls = []
        decision = {"action": "set_down", "answer": "uncertain", "evidence": [1], "reason": "Stop."}

        def respond(request, *, timeout):
            urls.append(request.full_url)
            return json_response(decision)

        with patch("touch_to_act.urlopen", side_effect=respond):
            planner = openai_planner("test-key", "test-model", base_url="https://proxy.example/v1/")
            run_trial("half-full", planner, seed=0, protocol="active")
        self.assertEqual(urls, ["https://proxy.example/v1/responses"])


if __name__ == "__main__":
    unittest.main()

