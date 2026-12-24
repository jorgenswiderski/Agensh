# Decisions: running a team of Codex workers on your own ChatGPT plan

Org setting: version 1, section "default".
Personal loosenings in force: none.

### 1. Sign in with ChatGPT, OpenAI's sign-in for open-source apps on their user's machine
- **Level:** Note
- **Status:** decided by the agent (Note)
- **Stakes touched:** data and exposure
- **Work-up:** A. "Sign in with ChatGPT" for this app: OpenAI documents it for this use, the owner sees and can end the app's access in ChatGPT's settings, and it works for any number of workers. B. Copy Codex's own sign-in (`~/.codex/auth.json`) into the workers: nothing to set up, but its refresh token can be used only once, so workers would sign each other and the owner's own Codex out. A wins.

### 2. Register as agensh-jorgenswiderski
- **Level:** Note
- **Status:** decided by the agent (Note)
- **Stakes touched:** none
- **Work-up:** OpenAI shows this name on its consent page and in ChatGPT's settings, and its terms ask an app not to pass itself off as another open-source project. A. `agensh-jorgenswiderski`: says it is this fork. B. `agensh`: the name of Microsoft's project, which this is not. A wins. The owner can change the name on the consent page.

### 3. The model proxy adds the access token; the refresh token stays on the host
- **Level:** Note
- **Status:** decided by the agent (Note)
- **Stakes touched:** data and exposure
- **Work-up:** A. The runner renews the token on the host, and only the stack's model proxy gets the current access token, which lasts an hour: workers never hold a credential. B. Give each worker the access token, as OpenAI's example for one Codex does: no proxy between them, but every worker's shell could read it, and Codex would restart every hour. A wins. That OpenAI's rules allow a local proxy for the owner's own workers is this fork's reading; no rule names the case.

### 4. At the plan's limit, or without a sign-in, the whole team waits
- **Level:** Note
- **Status:** decided by the agent (Note)
- **Stakes touched:** reliability
- **Work-up:** OpenAI asks apps to pause at the limit and does not say when it ends. A. The proxy holds the team's requests and one tries every 5 minutes: a run survives, though its clock goes on, as with Claude. B. Pass the refusal on: Codex gives a turn up after a few tries, and the worker loses the event it was working on. A wins.

### 5. Say before the sign-in that use beyond the plan can cost money
- **Level:** Note
- **Status:** decided by the agent (Note)
- **Stakes touched:** cost
- **Work-up:** Within the plan's limits a run costs nothing more. If the owner has let apps use ChatGPT credits, use beyond the limits spends them, and automatic purchases can add more. A. `login codex` says so and asks before it signs in. B. Only document it. A wins: the workers run unattended.

### 6. Found in review: anything on the stack's network can use the plan through the proxy
- **Level:** Note
- **Status:** decided by the agent (Note)
- **Stakes touched:** data and exposure
- **Work-up:** A. Keep it so and say it in the docs: the network is the stack's own, no CI job or port of the host joins it, and the workers, who run the least trusted code there, are the ones meant to use the plan. B. Give each worker a secret the proxy checks: it would keep out the stack's own services only (Gitea, Mattermost and the like), since a worker can read its own secret. A wins.
- **Finding on:** entry 3
