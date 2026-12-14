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

- Each PR has one scope, at most 400 changed lines and at most 10 files. Lines in tests and lockfiles don't count towards the 400. Split a larger change before review starts.
- A PR gets at most 3 fix rounds. If the review after round 3 still finds an `Important` problem, stop fixing and redesign the approach. There is no round 4.
- Before building the redesign, state the root problem and the new approach, and get Ryan's approval.
- Moving the same problem to a new PR, or splitting the PR, does not restart the count. Only an approved redesign does.

## When no model qualifies to verify

The usual order of models is in the maintainer's own setup. Use this section only when that order leaves nobody, because each model there built or fixed the change, reported one of its hunt findings, or is disabled, at its quota hard stop, or stalled.

- Verifier: Gemini 4 Hydrogen, medium effort.
- Second opinion: Gemini 4 Neon, medium effort, only when the usual second-opinion order also leaves nobody, even if Neon reported some of the findings.
- If Hydrogen built, fixed or reported a finding in the change, or Neon built or fixed it, do not use this fallback for that model's role. Ask Ryan.
- Say in the verdict comment that this fallback was used and why.
- All other review rules from the maintainer's setup still apply.
