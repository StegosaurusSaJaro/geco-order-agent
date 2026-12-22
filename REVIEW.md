# Review rules: GECO Order Agent

## What failure looks like here

- Orders: a Buyer is charged the wrong price, stock is deducted twice, or an old Confirm button still works after the draft changed.
- Missing items: the bot leaves out something the Buyer asked for without saying so.
- AI replies: the AI supplies a price, stock figure, allergen fact or discount instead of the database, or the bot says it did something it did not do.
- Food safety: an unknown allergen or halal fact is answered as "no", or an unconfirmed answer reaches another Buyer.
- Learning: a substitute or a general word such as "milk" is saved as a learned word, or one Account's word changes another Account's orders without Staff approval or a second Account agreeing.
- Agents: an agent spends money, changes an order or messages a Buyer outside the limits Staff set, or keeps working while paused.
- Messages: a Buyer gets the same notice twice, or a follow-up after tapping stop.
- Database: a signed-out user can read or write a table, Staff get more rights than the action needs, or a migration loses existing data.
- Secrets: a key, token or connection string appears in code, logs or a PR.

## Skip

- `bot/uv.lock`, `dashboard/package-lock.json`, `dashboard/.next/`

## Guarded checks

- `scripts/check-db.ps1`
- `supabase/tests/`
- `bot/tests/conftest.py`, `bot/pyproject.toml`
- `bot/tests/guardrail_set.json`, `bot/tests/eval/`
- `dashboard/package.json`, `dashboard/tsconfig.json`, `dashboard/next.config.ts` or any other `dashboard/next.config.*`
- `.github/workflows/`
- `REVIEW.md`

Changes to row policies, grants, `security definer` functions or sign-in are High, even in a small PR.

## Findings

- Tag each finding `Important`, `Nit`, or `Pre-existing`.
- Cite a file and line for every finding.
- At most 3 nits per review.
- Open the summary with the finding count, or say "nothing to fix".

## PR size and fix rounds

- Each PR has one scope, at most 400 changed lines and 10 files. Test lines don't count towards the 400. Lockfiles, generated files and the paths under Skip count towards neither limit. Split a larger change before review.
- Build a feature in full on one working branch off `capstone` until the full gate passes, then cut it into PRs along clear seams (for example migration, then db layer, then bot handlers, then dashboard). The 400-line and 10-file limit applies to each PR opened, not to how the work is planned or built. Each PR passes CI on its own and they merge in order; hunts, verify and the 3 fix rounds stay per PR.
- A PR gets at most 3 fix rounds, whatever changes in it, including a redesign. If the review after round 3 still finds an `Important` problem, close that PR and redesign the approach. This repo allows no fourth round, even for a small fix. This replaces the exception in the maintainer's setup.
- The count follows the problem. A new PR or a split that carries the problem keeps its count, unless it is the approved redesign described below. A split that does not carry the problem starts at zero.
- Two failed attempts at the same problem, in any PR and including a rebuild before review, stop the work until Ryan chooses what to do, as in the maintainer's setup. An attempt fails when a review, a hunter or the orchestrator's own check finds the same kind of wrong result.
- Before building the redesign, state the root problem and the new approach, and get Ryan's approval. Build it in a new PR, which gets its own 3 fix rounds.

## Tests first in flagged modules

- A change to the Team job runner (#113), order line units and pricing (#110), offer judgement (#109), Buyer message delivery (#108), the pause gate (#111) or Telegram buttons (#112) is built tests first. Before writing code, list what else the change could break (callers, other copies of the same rule). Then write failing tests for the risky paths, including the classes that came back before: units priced as packs, a Buyer sent the same message twice, an agent write that skips the pause check. Then write code until they pass and run the full gate.
- Exploratory work whose design is still moving is exempt.

## Merging and re-syncs

- A branch does not have to be up to date with `capstone` to merge. CI runs on every push to `capstone`; a red run there is fixed before the next merge.
- Merging `capstone` into a PR keeps its earlier verdict when CI passes on the new head and no file the PR changes was also changed on `capstone` since that verdict. Otherwise the gate reruns and the verdict is redone. This replaces the maintainer's rule that a gate run holds only for one head and base SHA.

## When no model qualifies to verify

The usual order of models is in the maintainer's own setup. Use this section only when that order leaves nobody, because each model there built or fixed the change, reported one of its hunt findings, or is disabled, at its quota hard stop, or stalled.

- Verifier: Gemini 4 Hydrogen, medium effort.
- Second opinion: Gemini 4 Neon, medium effort, only when the usual second-opinion order also leaves nobody, even if Neon reported some of the findings.
- If Hydrogen built, fixed or reported a finding in the change, or Neon built or fixed it, do not use this fallback for that model's role. Ask Ryan.
- Say in the verdict comment that this fallback was used and why.
- All other review rules from the maintainer's setup still apply.
