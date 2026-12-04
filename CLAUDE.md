# Working in this repo

## Commits and PRs
- No AI attribution: no "Co-Authored-By: Claude", session links or "Generated with" lines in commits or PR descriptions.
- Work on a branch and open a PR. Never push straight to `main` (the bot's data commits are the only exception).
- Don't merge a PR without the other person's OK.
- Merge `main` into a branch to fix conflicts; never rebase or force-push a branch someone else opened.
- Also follow `REVIEW.md` when changing anything that names a hospital.

## Data accuracy (most important)
- Figures come only from the HSE dashboard via `python -m edtracker update` / `backfill`, and for Northern Ireland from NI Direct via `python -m edtracker ni`. Never edit the figure files by hand (`data/history/`, `data/latest.json`, `data/history.json`, `data/state.json`, `data/ni/`).
- Never guess or fill in a missing number. Blanks stay blank, and HSE quirks get logged in `state.json` (`data_notes`).
- A day that fails its checks is never stored. Don't loosen the checks just to make a run pass.
- Keep the `latest.json` / `history.json` format, because the site depends on it.
- Present the HSE (Republic of Ireland) figures as "busier than usual", never as a waiting time.
- The NI figures are a waiting time, but for the department, not for any one patient: always say it's the median wait of people waiting now, to be seen by a clinician, and that triage decides who goes first.

## Before pushing
- `python -m pytest -q` must pass.
- If you change `site/` or `data/locations.json`, also run `python checks/site_check.py check-output` (all checks must pass).
- Changes to ages in `data/locations.json` need a second person to check them: a wrong age can send a child to the wrong hospital.

## Keep as is until a clinician has signed off
- The `noindex` line in `site/index.html`.
