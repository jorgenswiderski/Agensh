# Decisions: running a team of Codex workers on your own ChatGPT plan

Org setting: version 1, section "default".
Personal loosenings in force: none.
No sign-off was needed: 0 Decide, 0 Confirm, 8 Notes.

### 1. Sign each worker in with a `codex login` of its own
- **Level:** Note
- **Status:** decided by the agent (Note)
- **Stakes touched:** data and exposure
- **Work-up:** A. One `codex login` for each worker, kept apart from the owner's own: Codex's normal sign-in, which T3 Code uses by default too, and OpenAI's rule of one `auth.json` per runner; the owner signs in once per worker. B. "Sign in with ChatGPT", OpenAI's sign-in for open-source apps: one sign-in for the team, and workers never hold a credential. It was built first and works, but OpenAI refuses the owner's account for it (`subscription_sharing_user_not_eligible`), as it does other paying customers'. C. One login for all workers: Codex renews a login and thereby ends the one before, so the workers would sign each other out. A wins as long as OpenAI refuses B; the branch `feat/codex-subscription` keeps B. Asked about the refusal, Jorgen Swiderski answered "Personal Plus or Pro", an option that named A as what I would look at next.

### 2. Keep the logins in ~/.config/agensh/codex, one directory each
- **Level:** Note
- **Status:** decided by the agent (Note)
- **Stakes touched:** where data is stored (protected); data and exposure
- **Work-up:** A. Directories only the owner can read, next to the Claude token: outside every checkout, and `subscription.py logout codex` ends the logins. B. Copies of the owner's `~/.codex/auth.json`: nothing to set up, but the copies and the original would end each other. A wins.

### 3. The worker's own user can read its login
- **Level:** Note
- **Status:** decided by the agent (Note)
- **Stakes touched:** data and exposure
- **Work-up:** Codex runs as the worker's user and has to read and renew its login, so what the worker runs can read it too, and a login can do more than ask a model. A. Accept that and say so before the sign-in and in the docs: it is what holds for any Codex, the default network lets workers out to OpenAI's two hosts alone, and the copy is outside everything a run archives. B. Have a proxy add the login to the requests, so that workers never hold it: Codex has no such mode for its own logins, and OpenAI says to run Codex and let it renew the file. A wins.

### 4. Root puts a renewed login back on the host during the run
- **Level:** Note
- **Status:** decided by the agent (Note)
- **Stakes touched:** reliability; data and exposure
- **Work-up:** A renewal ends the login that is on the host. A. The worker's root process looks every second and at the end, and writes back only a newer login of the same account: only a container killed within that second loses the login, and the owner then signs that worker in again. B. Mount the host's file for the worker's user: simplest, but what the worker runs could then write into the owner's directory. C. Write back at the end only: a killed container signs the login out for good. A wins.

### 5. At the plan's limit, workers wait for the reset
- **Level:** Note
- **Status:** decided by the agent (Note)
- **Stakes touched:** reliability
- **Work-up:** Codex ends its turn at the limit. A. The adapter asks Codex when the plan resets, waits, and tells it to go on: a run survives, though its clock goes on, as with Claude. B. Pass the failure on: the worker loses the event it was working on. A wins.

### 6. Say before the sign-in that use beyond the plan can cost money
- **Level:** Note
- **Status:** decided by the agent (Note)
- **Stakes touched:** running cost (protected)
- **Work-up:** Within the plan's limits a run costs nothing more. An owner who has ChatGPT credits, or buys them automatically, spends them beyond the limits. A. `login codex` says so and asks before it signs in. B. Only document it. A wins: the workers run unattended.

### 7. Refuse skills that start agents of their own
- **Level:** Note
- **Status:** decided by the agent (Note)
- **Stakes touched:** reliability
- **Work-up:** Such agents would need logins too, and a run does not know beforehand how many it will start. A. Refuse the configuration and say why. B. Lend them a worker's login: they would sign the worker out. A wins.

### 8. Found in review: a hostile worker can replace the login that is kept for the next run
- **Level:** Note
- **Status:** decided by the agent (Note)
- **Stakes touched:** data and exposure
- **Work-up:** What the worker runs can write its copy of the login, and root puts a newer one of the same account back on the host; whether it is genuine shows only at OpenAI. A. Keep it so, and say in the docs to sign in again after a run that is not trusted: such a worker can already read, use and end its login. B. Compare the account named inside the tokens too: a worker can still pair a made-up access token with another account's refresh token. C. Have root renew the login itself: OpenAI says to leave that to Codex. A wins.
- **Finding on:** entry 4
