# RUNBOOK — from this pack to a submittable entry

Deadline: **2027-01-05 23:59 UTC**. Entry = Kaggle Writeup (≤2,000 words,
cover + 3 figures in `figures/`) linking a GitHub repo + 40-char commit SHA
containing `submission.yaml`, `serve.py`, and `artifacts/` from the dev run.

## Blockers on the build machine (2026-12-19)

- No Docker, no `uv`, no `gcloud` on this VM; 4 CPUs / ~7 GB RAM.
  Dev run needs Docker + ~10 GB disk for base images, task containers at
  2–4 CPUs / 4–12 GB each, plus 2 CPUs / 4.25 GB serve stack per trial.
  Realistically: Americo's SUSE laptop (Docker) or a rented VM.
- No `HF_TOKEN`: dev tasks are a gated Hugging Face dataset
  (`google/physical-engineerings-last-exam`). Accept terms signed in as
  Americo, create a read token, keep it in an env file outside the repo.
- No Google Cloud project/proxy: local runs of `google-cloud/*` models go
  through `kit/model_proxy` (LiteLLM → Vertex AI) **billed to Americo's own
  GCP project**. Hidden-test runs use the sponsored model; dev runs do not.
  Cost driver = Opus tokens across 29 tasks × up to 6 h each, plus judge
  calls (rubric/checks-judge tasks). Mitigate: run 3–5 tasks first, read
  token usage in `results.json`, extrapolate before the full 29.
  **Do not start a full dev run without Americo approving the GCP spend.**

## Exact sequence (on a Docker machine)

```bash
git clone https://github.com/google-research/ple.git
cd ple
uv tool install harbor==0.20.0 --with websockets
# HF: accept dataset terms in browser, then:
export HF_TOKEN=<read token>
# Model proxy (billed to your GCP project):
gcloud auth application-default login
export VERTEXAI_PROJECT=<project> MODEL_PROXY_KEY=$(openssl rand -hex 24)
kit/model_proxy/start.sh &
export MODEL_PROXY_URL=http://localhost:4000
# Entry repo = this pack, its own git repo:
cp -r ../ctt-lean-engineer ../my-harness && git -C ../my-harness init -q
uv run python -m kit check ../my-harness          # smoke + MCP + artifacts review
uv run python eval/run.py ../my-harness --tasks wind-diaphragm-shear,lv-cable-sizing,fire-test-validation-memo
# read runs/<name>-<time>/results.json: scores + token usage -> cost decision
uv run python eval/run.py ../my-harness           # full 29, writes artifacts/
git -C ../my-harness add -A && git -C ../my-harness commit -m "harness and dev artifacts"
uv run python -m kit check ../my-harness          # must end: ready to submit
# push to GitHub (public or private + PLE-submission app), note commit SHA
```

## Rules checklist

- [ ] `model_api` in `submission.yaml` = model actually called
      (`google-cloud/claude-opus-5-5`); artifacts generated with that model.
- [ ] No API keys anywhere in the repo; env file stays outside.
- [ ] `artifacts/` only from `eval/run.py`; never hand-edited.
- [ ] No hard-coded answers / task detection; harness never reads artifacts.
- [ ] Apache-2.0 `LICENSE` present (winner open-source requirement).
- [ ] Writeup ≤2,000 words (`WRITEUP.md`), cover + 3 figures attached.
- [ ] Only 3 scored submissions total — do not burn one on an unchecked pack.
- [ ] Stage 1 writeups judged by 2027-01-19; top 100 to hidden 56 tasks;
      winners on performance–cost Pareto frontier, mean ≥ 0.138 to win.

## Baseline to beat

Organizer Pi+Opus template, public dev manifest: mean **0.491**, median
0.516, 4/29 zeros. Our edge is zero-avoidance + token discipline, not a
stronger model. If the 3-task pilot shows zeros or runaway tokens, fix
before the full run — the full run is the expensive step.
