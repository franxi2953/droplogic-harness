# Contributing

Create a topic branch and use a fresh data directory for development. Use fictional identifiers and small, deterministic fixtures in tests. A reproducible issue should include the commit, operating system, Python version, minimal steps and expected and observed results. Attach only a reviewed, sanitized extract if the issue involves a run.

## Local checks

From the repository root, with the Python environment from the installation guide active, run:

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q tests/test_tool_origin.py tests/test_prompt_cache.py
```

Install Node.js and npm to run the JavaScript checks:

```bash
npm ci
npm test
```

The Python command above runs a targeted offline subset. For changes that affect configuration, run history or provider adapters, run the relevant modules under `tests/` as well. For browser navigation, install Chromium with `npx playwright install chromium` and run `npm run test:navigation`. Live benchmarks and provider probes can control a device or submit billable requests. Choose the offline tests for routine development.

Describe the behavior change and checks performed in the pull request. A UI change benefits from a screenshot made with synthetic data. [Installation](docs/getting-started/installation.md) · [Security](SECURITY.md)
