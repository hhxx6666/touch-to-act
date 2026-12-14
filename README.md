# Touch to Act

**What is moving inside an opaque cup?** A standard-library Python experiment in tactile probing. The assistant weighs the cup first, then decides whether to probe. From the feedback it can run one more probe, change how it carries the cup, or put the cup down when the evidence is insufficient. Every conclusion traces back to the wrist-force observations that produced it.

[简体中文](README.zh-CN.md) · [Changelog](CHANGELOG.md) · [MIT](LICENSE)

![Lateral wrist-force probing signatures and adaptive stopping flow across three matched-weight opaque cups](docs/probing-waveforms.svg)

## Run it

Python 3.10 or newer, no third-party dependencies. Install it from the release tag without cloning:

```bash
pip install https://github.com/hhxx6666/touch-to-act/archive/refs/tags/v0.3.0.tar.gz
touch-to-act --version
```

Or run directly from a checkout, with or without installing the CLI entry point (`pip install -e .`):

```bash
python touch_to_act.py --scenario loose-object
python touch_to_act.py --replay
python touch_to_act.py --benchmark
python -m unittest -v
```

After `pip install -e .`, the same commands work as `touch-to-act --scenario loose-object` (or `touch-to-act --version`).

The first command prints the probes, the answer, the evidence IDs and the transport result. The second holds the weighing observation and the allowed actions fixed, swaps only the weak-probe reading, and asks the same planner what to do next; both branches stop at a decision. The third runs the matched-weight comparison, and `--details` gives the full JSON trace of every trial.

## Same 443 g — now what?

Seed 0 by default. All three opaque cups share one set of noise parameters, so the reading after lifting is identical. The hidden configuration is revealed only when evaluating.

| Hidden contents | Lateral residual force RMS after the weak probe | Next action | Final answer |
| --- | ---: | --- | --- |
| Half-filled liquid | 0.1376 N | Carry at low acceleration | Signs of liquid sloshing, observation 2 |
| Fixed ballast | 0.0038 N | Add a firmer return probe | No internal motion within the probe range, observation 3 |
| Loose solid | 0.0038 N | Add a firmer return probe | Signs of a loose object striking the cup, observation 3 |

The weak probe traverses 2 cm. The second probe returns along the same path at a higher preset acceleration. After stopping, the controller measures the lateral force RMS for half a second, and during the constant-acceleration phase it measures the largest lateral force jump between adjacent samples. The first gives a sustained-slosh signal, the second a short impact. The firmer probe is what lets a loose solid that stayed put during the weak probe finally shift. An empty cup and a slippery liquid cup are available through `--scenario empty` and `--scenario slippery`.

### Offline rule comparison

Every protocol uses the same 12 seeds, three matched-weight cups per seed, 36 rounds in total. Abstentions count in the accuracy denominator. Without probing, the rule policy abstains because its evidence does not support an answer.

| Protocol | Correct / total | Abstentions | Mean probes | Spill-free transports |
| --- | ---: | ---: | ---: | ---: |
| Weigh only | 0 / 36 | 36 | 0 | 0 |
| Fixed weak probe | 12 / 36 | 24 | 1 | 12 |
| Fixed two probes | 36 / 36 | 0 | 2 | 36 |
| Adaptive stopping | 36 / 36 | 0 | 1.667 | 36 |

The fixture approximates liquid with a damped pendulum and a loose solid with one-dimensional sliding plus impact, and models slipping and spilling with thresholds. The rule thresholds are set against this simulated signal. These numbers show the protocol can separate the cases. Real liquids and solids can produce overlapping signals, so recalibrating against measured data — and keeping the abstain option — is the sensible next step.

## Stress-test the planners

The `stress` simulation condition varies sensor noise, total and moving mass, grip friction, rolling resistance and liquid damping. Matching weights and disturbances stay paired across the three hidden contents. Rules and Gaussian naïve Bayes share evaluation seeds 0–11. Bayes calibrates on reference seeds −32 through −1 in a separate random stream. The `touch-to-act:v2` seed scheme uses the stream and signed seed.

```sh
python touch_to_act.py --benchmark --condition stress --planner rules --seed 0 --trials 12
python touch_to_act.py --benchmark --condition stress --planner bayes --seed 0 --trials 12
```

| Active planner, 36 cases per condition | Reference correct | Stress correct | Stress abstentions | Mean stress probes |
| --- | ---: | ---: | ---: | ---: |
| Rules | 36 | 30 | 6 | 1.778 |
| Gaussian naïve Bayes | 36 | 26 | 4 | 1.944 |

Both stress runs recorded zero drops, spills and planner errors under the simulator's thresholds. The output reports these outcomes separately from classification accuracy. Use `--details` for the per-trial parameters. Liquid damping is a simplified proxy for viscosity. These results come from simulation.

## Connect GPT

Set `OPENAI_API_KEY` in the local environment, then run the commands below. `--model` or `OPENAI_MODEL` overrides the default `gpt-5.4-mini`, and `OPENAI_BASE_URL` (default `https://api.openai.com/v1`) routes requests through a custom gateway or OpenAI-compatible Responses API endpoint.

```bash
python touch_to_act.py --planner openai --scenario loose-object
python touch_to_act.py --planner openai --replay
python touch_to_act.py --planner openai --benchmark --trials 1
python touch_to_act.py --planner openai --benchmark --condition stress --seed 0 --trials 1
```

The Responses API receives only the question, the observations so far and the allowed actions. The scenario name, the seed and the ground truth stay local. The response carries an action, an answer, evidence IDs and one sentence of reasoning. Actions fixed by the protocol are executed locally; the action the model chooses is validated by the local program. On a timeout or an invalid decision the simulation puts the cup down. A single active trial makes at most 3 API requests, a replay 2, and each benchmark seed at most 18. The adapter and its error paths are tested against stubbed responses; live model performance is still unmeasured.

## Related work

- **VLA-Touch** already re-plans with GPT-4o and tactile feedback, and ran a real-robot task deciding whether a lidded cup held water and where to place it. [Section 4 of the paper](https://arxiv.org/html/2507.17294v2#S4) · [GitHub](https://github.com/jxbi1010/VLA-Touch)
- Real-robot studies estimate liquid properties inside containers from lateral perturbation and dynamic tactile sensing, and solid granular contents from force and vibration. [RSS 2022](https://www.roboticsproceedings.org/rss18/p072.html) · [IROS 2023](https://arxiv.org/abs/2307.15646)
- Gathering the information an answer needs through robot actions already has its own task and simulation benchmark. [Manipulation Question Answering](https://www.yuhongdeng.com/MQAweb)

What this prototype adds is a small runnable experiment: **matched-weight blind trials, a probe-budget comparison, and a replay that swaps one reading**. The next step is a real wrist-force dataset, and repeating the same blind protocol to compare rule and GPT accuracy, abstention rate and mean probe count.

## License

[MIT](LICENSE)
