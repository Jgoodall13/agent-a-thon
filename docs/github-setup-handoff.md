# GitHub setup for the ship loop (Phase 0b)

What `publisher`, `test_monitor` and `release` need. **Jacob does steps 1 to 5 in the browser; Claude Code does the rest.** About 20 minutes.

**Status: done (2026-12-09).** `tb-github-write` is v1; the ship loop is verified live (see CLAUDE.md, Phase 3).

**The design:**
- The agent writes to GitHub only through a Foundry toolbox, `tb-github-write`, so the GitHub token never enters the container.
- Only `publisher` and `release` get that toolbox.
- The token can write partner code, pull requests and issues. It **can't change workflows**, so the agent can't weaken its own CI.

## 1. Create the repo

On github.com, under your personal account (`Jgoodall13`), create **`cronus-integrations`**:
- Public is recommended. Actions minutes and the gitleaks action are free for public repos, judges can browse it, and everything in it is fictional.
- No README, no .gitignore, no license: Claude Code pushes the bootstrap (step 6).

## 2. A project board that moves by itself

1. Create a GitHub Project (Board layout) named **CRONUS partner onboarding**, and link it to the repo.
2. In the project's **Workflows**, turn on:
   - **Auto-add to project**: filter `is:issue,pr` on `cronus-integrations`.
   - **Item closed** → Done.
   - **Pull request merged** → Done.

The agent opens an onboarding issue and a PR that closes it, and the board follows. The token needs no Projects permission: fine-grained tokens can't write to a personal account's projects anyway.

## 3. Protect `main`

**Settings → Rules → Rulesets → New branch ruleset** for `main`:
- Require a pull request before merging, with **Required approvals 0**. The agent's token is yours, and GitHub won't let you approve your own PR, so 1 or more blocks every merge. Your approval in the agent's chat is the human gate.
- Leave **Require deployments to succeed** off (there are no deployment environments).
- Require status checks to pass: `pytest` and `gitleaks`. They appear after the first CI run; add them then.
- Block force pushes.

## 4. A fine-grained token for the agent

**Settings → Developer settings → Fine-grained tokens → Generate new token**:

| Setting | Value |
|---|---|
| Name | `erp-integrator-tb-github-write` |
| Expiration | 30 days |
| Resource owner | `Jgoodall13` |
| Repository access | **Only select repositories** → `cronus-integrations` |
| Contents | Read and write |
| Pull requests | Read and write |
| Issues | Read and write |
| Actions | Read |
| Commit statuses | Read |
| Metadata | Read (automatic) |
| **Workflows** | **No access** (so the agent can't edit CI) |

Paste the token **only** into the Foundry dialog in step 5. Never put it in chat, `.env` or the repo.

## 5. The Foundry toolbox

In the Foundry project, the same way as `tb-erp-readonly`:
1. Add an MCP connection, **`GitHubMCP`**, to the GitHub remote MCP server:
   - URL: `https://api.githubcopilot.com/mcp/`
   - Header `Authorization`: `Bearer <the token>`
   - Header `X-MCP-Toolsets`: `repos,pull_requests,actions,issues`
   - **No quote marks anywhere, and exactly one space after `Bearer`.** A quoted key fails with `Failed to add header '"Authorization"'`; two spaces fail with "Authorization header is badly formatted" (both hit on 2026-12-09).
2. Create a **new** toolbox **`tb-github-write`** with only that connection (not `tb-erp-readonly`: one toolbox per permission tier). Turn **Tool search off** (as with `tb-erp-readonly` v2), so the tools are listed by name and the code's allowlist applies.
3. Tell Claude Code the toolbox version number.

## 6. Then Claude Code

- Pushes the repo bootstrap: `README.md` and `.github/workflows/partner-ci.yml` (`pipeline.adapter.repo_bootstrap()`). This uses your git credentials, from this machine, once.
- Lists the toolbox's tools, and pins the version and a tool allowlist, as `bc_mcp.py` does for Business Central.
- Replaces the stubs:
  - `publisher`: onboarding issue, branch `partner/<slug>`, one commit with the PR files (`push_files`), draft PR that closes the issue.
  - `test_monitor`: waits for the `partner-ci` checks on the PR (`pull_request_read` → check runs) and turns failures into deviations for the engineer.
  - `release`: after your approval, marks the PR ready and merges it (`merge_pull_request`), then comments on the issue.
- Grants nothing new in Azure: the toolbox carries the credential.

Tools we expect to use (GitHub MCP server README; Claude Code checks them against the live tool list): `create_branch`, `push_files`, `create_pull_request`, `pull_request_read` (`get_check_runs`), `merge_pull_request`, `issue_write` (`create`), `add_issue_comment`.
