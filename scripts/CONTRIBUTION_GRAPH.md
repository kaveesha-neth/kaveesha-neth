# Contribution continuity setup

In the profile repository, open Settings → Secrets and variables → Actions and add:

* `CONTRIBUTION_TOKEN`: a personal token owned by `kaveesha-neth`, initially a classic PAT with only `read:user`. Do not add broad `repo` access. The generator checks the viewer identity and rejects GraphQL errors. [GitHub GraphQL authentication](https://docs.github.com/en/graphql/guides/forming-calls-with-graphql) and [contribution calendar schema](https://docs.github.com/en/graphql/reference/users) describe token permissions and aggregate contributions.
* `STREAK_LEDGER_TOKEN`: a separate fine-grained PAT owned by `kaveesha-neth`, repository access limited to `streak-keeper`, with Contents **read-only** (Metadata read is implicit). [Contents API permissions](https://docs.github.com/en/rest/repos/contents#get-repository-content).

The built-in `GITHUB_TOKEN` handles checkout and publishing; no publishing PAT is needed. Allow Actions to write repository contents. Branch rules must allow the bot's direct fast-forward updates. Checkout v5 uses Node 24 and requires runner v2.327.1 or later; `ubuntu-latest` supplies a compatible runner and Python 3. No packages are installed.

After deployment, open Actions → Update Contribution Continuity → Run workflow → main. Four daily UTC refreshes also run. The first 00:23 run follows the intended final protection window; scheduling can be delayed by GitHub. Schedules require an active default-branch workflow and may be disabled after prolonged repository inactivity.

Local validation: `python -m unittest discover -s scripts -p test_protected_contribution_graph.py`.
Live generation: explicitly set both token environment variables, then run `python scripts/generate_protected_contribution_graph.py`. Never put tokens in files or command history. Without credentials, the checked-in assets show “Awaiting first data refresh” and contain no statistics.

The graph covers 365 UTC calendar dates, including today. Today has streak grace if inactive for the relevant streak. Values of 365+ are lower bounds on current streaks; no all-time records are claimed. Freeze days count only days with one reported contribution and a recorded fallback. Mixed days retain organic intensity. Organic consistency = days with estimated organic activity / days with nonzero GitHub activity. Pending fallbacks do not count as active or extend streaks.

One contribution is subtracted per validated, deduplicated fallback date. This assumes that fallback is eligible and indexed by GitHub, and does **not** independently verify individual commits. The ledger's date is authoritative; UTC is used for the query and graph. Only aggregate counts and fallback status are rendered; ledger timestamps, observed counts, repository contents and credentials are excluded. A missing ledger is accepted only after repository and Contents access succeed and a directory listing confirms absence. Authentication, malformed data, ambiguous/truncated listings and API failures stop generation before assets are replaced. Existing assets remain on fetch/render failure.

Publishing uses the GitHub Actions bot author and committer identity, so graph refresh commits do not become personal contributions. Explicit `git add` paths detect newly generated untracked SVGs. If remote main changes during generation, publishing fails safely; rerun the workflow. Pushes never force or overwrite remote history. Tests use synthetic fixtures only in memory or temporary directories; never copy previews into published assets.
