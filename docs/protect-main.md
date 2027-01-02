# Protect `main`

The `gate` job of `deploy-dev.yml` stops a deployment when the checks did not pass. It cannot stop a bad push to
`main`, and a person who can push can also change the gate. Only GitHub's branch protection does that.

**Is it available?** According to GitHub's documentation (read through search results on 2027-01-01, not on the page
itself), protected branches are free for public repositories. A private repository needs a paid plan: GitHub Pro for a
personal account, or GitHub Team for an organization. On the Free plan the rule does not work once this repository is
private. Users report that the newer "rulesets" may need GitHub Team for a private repository, so use the classic rule.

## Steps for the owner

1. If the repository is private, first get GitHub Pro: your picture, **Settings > Billing and licensing**.
2. In the repository, open **Settings > Branches > Add branch protection rule** (choose the classic rule).
3. Branch name pattern: `main`.
4. Turn on **Require a pull request before merging**. Leave **Require approvals** off while there is one person: nobody
   can approve their own pull request.
5. Turn on **Require status checks to pass before merging** and **Require branches to be up to date before merging**.
   Add these six checks:
   - `backend lint and test`
   - `frontend lint, test and build`
   - `terraform fmt and validate`
   - `checkov`
   - `semgrep`
   - `gitleaks`

   Do not add `plan dev`: it runs only when `infra/` changes, and every other pull request would wait for it forever.
6. Turn on **Do not allow bypassing the above settings**. Leave force pushes and deletions off. Save.
7. Check it: **Settings > Branches** lists the rule without a warning that it is not enforced. Check again after every
   change between public and private.

`scripts/ship.sh` works with this rule. If `main` moved in the meantime, GitHub refuses the merge: update the branch
and ship again. A renamed check in `ci.yml` must also be renamed in the rule.
