# Changelog

## 0.3.0

- Add zero-dependency `pyproject.toml` packaging with a `touch-to-act` CLI entry point, single-source dynamic `__version__` (`--version`), and a README tactile probing waveform/decision-tree SVG diagram (`docs/probing-waveforms.svg`).
- Add `OPENAI_BASE_URL` support (normalizing trailing slashes and optional `/responses` suffixes) with unit tests.
- Eliminate hardcoded `0.2.0` archive naming in CI, expand CI to Python 3.13 + `ruff check`, and verify editable installation and CLI version parity in CI.

## 0.2.0

Released from v0.2.0-rc.1 without code changes.

- Derive separate deterministic random streams for calibration and evaluation using signed case seeds. Both planners receive the same evaluation inputs.
- Refresh reference and stress simulation results with 12 evaluation seeds and three matched cups per seed. Reproduction commands and the published summary are in the [benchmark section](README.md#stress-test-the-planners).
- Run the offline demo with Python 3.10 or later. From an extracted source archive, use `python touch_to_act.py --replay` and `python -m unittest -v`.
