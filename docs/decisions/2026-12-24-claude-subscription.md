# Decisions: running a team on your own Claude subscription

Org setting: version 1, section "default".
Personal loosenings in force: none.

### 1. Sign the workers in with a token from `claude setup-token`
- **Level:** Note
- **Status:** decided by the agent (Note)
- **Stakes touched:** data and exposure
- **Work-up:** A. `claude setup-token`: Claude Code's own sign-in for places without a browser; one file, valid for a year, limited to Claude Code; the owner makes it once. B. Copy the host's `~/.claude/.credentials.json` into the workers: nothing to set up, but its refresh token changes on use, so several workers would sign each other and the host out. C. A sign-in of Agensh's own: Anthropic says sign-in "must complete through Anthropic's own flow". A wins: it is the documented way, and works for any number of workers. That a team of agents on one person's plan is within Anthropic's terms is this fork's reading; its pages do not mention one.

### 2. Name Agensh as the app in the workers' requests
- **Level:** Confirm
- **Status:** overturned by Jorgen Swiderski: picked B
- **Stakes touched:** cost
- **Work-up:** A (recommended). Leave Claude Code's own label for `claude --print`: nothing to defend, but users report that it uses up the 5-hour limit about 1.5 to 3 times as fast (anthropics/claude-code#97074). B. Set `CLAUDE_CODE_ENTRYPOINT=agensh`, as T3 Code sets its own name: reported to be counted like interactive use; Anthropic has not said whether it is meant for this. Picked B: "if T3 does it, we can do it".

### 3. Workers talk to Anthropic themselves, through a way out that allows only its host
- **Level:** Note
- **Status:** decided by the agent (Note)
- **Stakes touched:** data and exposure
- **Work-up:** A. Each worker's Claude Code connects to `api.anthropic.com` over its own TLS, and the `egress-proxy` service lets it reach that host alone: nothing of Agensh's handles the sign-in or the requests, and the workers stay offline otherwise. B. Send the requests through Agensh's model proxy with the token added there: keeps metering and token budgets, but Agensh would then handle the token and the requests, and Anthropic says developers may not "intermediate Claude.ai credentials or session tokens". C. Give the workers the open internet: simplest, and it drops the isolation. A wins.

### 4. At the plan's usage limit, workers wait for the reset
- **Level:** Note
- **Status:** decided by the agent (Note)
- **Stakes touched:** reliability
- **Work-up:** A. Wait (`CLAUDE_CODE_RETRY_WATCHDOG`): a run survives a limit, but its clock goes on, so a short run can end while waiting. B. Fail the request: the run ends sooner, but the workers' events are given up one after the other. A wins; the worker's log says when it is waiting.

### 5. Refuse what only the model proxy can do
- **Level:** Note
- **Status:** decided by the agent (Note)
- **Stakes touched:** cost
- **Work-up:** A stack on a subscription has no token budget and no route for a project's own model calls. A. Refuse a configuration that asks for either. B. Ignore the setting: a run would go on without the budget its owner set. A wins.

### 6. Found in review: a token budget that a skill sets was accepted, and nothing kept it
- **Level:** Note
- **Status:** decided by the agent (Note)
- **Stakes touched:** cost
- **Work-up:** Entry 5 refuses the budget of the setup, `AGENSH_MAX_MODEL_TOKENS`. A skill config of the owner's own could still set `max_model_tokens` for the `token_budget` skill: that skill asks the model proxy what the team has used, gets no answer on a subscription, and does nothing. A. Refuse it when the run is planned, for Claude and Codex: what entry 5 already says. B. Count the tokens from the workers' session logs: a budget would work on a plan too, but that is a feature of its own. A wins. The skill without a limit of its own is still accepted, because it then has nothing to keep.
- **Finding on:** entry 5
