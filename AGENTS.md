# AGENTS.md

## Hard Rules

- A decision lives on its GitHub ticket. The map only links to it. Build only what a ticket decides.
- Use the terms in `GLOSSARY.md`. Write Owner where you would write "user".
- Update `GLOSSARY.md` when a term is settled. It holds definitions only, with no implementation detail.
- Claim a ticket by assigning it to yourself before starting work.
- Every change goes on a branch from `main` and through a PR. Use conventional commits; change existing commits with fixups.
- Never wake the car. Read only state the car integration already polls.
- Passive mode never writes to the car or the charger.
- Stay within the command budget (30 Tesla commands per car per day) and change charging current at most every 15 minutes.
- MCP first: everything the Owner can see or do in the UI is also a tool in the LLM API, in the same change. UI and tools call one shared service layer.
- `docs/research/` holds snapshots of research tickets. A later decision on a ticket overrides them.
- Test every change. For a bug, write the failing test first and watch it fail. Coverage stays at 100% (branches too).
- Run `./check` before you push or say a change is done. Fix every failure, including ones already there.
- Every merged PR is a release: bump `version` in `manifest.json` and `pyproject.toml` together in each PR.
- Never print a full VIN. Tests use Tessi's first 8 characters and made-up ones after.

## Authority & Links

- [Map: Chargekeeper v1](https://github.com/markwallsgrove/chargekeeper/issues/1): destination, decisions, tickets, fog, out of scope.
- [Design mockups](https://claude.ai/artifact/KHJqK5LeLuL9c4K3t7AKHq): every screen of v1.
- `GLOSSARY.md`: the domain language.
- Ticket labels: `wayfinder:map`, `wayfinder:research`, `wayfinder:prototype`, `wayfinder:grilling`, `wayfinder:task`. Parked ideas: `future`.

## Setup / Test

- Needs the `gh` CLI, authenticated, with access to `markwallsgrove/chargekeeper`.
- Python 3.14. `python3.14 -m venv .venv && .venv/bin/pip install -r requirements_test.txt` sets up a workspace.
- `source .venv/bin/activate && ./check` runs ruff format, ruff, mypy (strict) and pytest, the same as CI.
- `pytest tests/test_config_flow.py -k <name>` runs one test.
- Integration code: `custom_components/chargekeeper/`. The LLM tools (`tools.py`) and the UI call `service.py`.

## Workflow

- `gh issue view 1 -R markwallsgrove/chargekeeper` loads the map.
- `gh issue list -R markwallsgrove/chargekeeper --state open --search "no:assignee -label:wayfinder:map -label:future"` lists unclaimed tickets.
- `gh issue edit <n> -R markwallsgrove/chargekeeper --add-assignee @me` claims a ticket.

## Stop Conditions

- A question the map or a closed ticket does not answer: ask the Owner rather than assume.
- A change that would wake the car or exceed the command budget: stop and ask.
- The answers to grilling and prototype tickets come from the Owner. Never answer them yourself.
