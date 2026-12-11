# Preparing a release

1. Build the candidate from a clean checkout. Compare the files that Git tracks with the files intended for users. Inspect configuration examples, test fixtures, images, report templates and release archives. Local output paths, operator or institution identifiers and full experiment records can identify a deployment even when no credential is present.
2. Keep private configuration, run data, deployment backups and generated reports outside the candidate. An ignore rule prevents new untracked files from appearing in ordinary status output. Removing an already tracked file from future commits also requires removing it from the Git index.
3. Review **history and refs before changing repository visibility**. A cleanup commit leaves its parents intact. Inspect all branches and tags that would be reachable in a public repository. Review releases, workflow artifacts, PRs, issues and wikis separately. Revoke or rotate exposed or uncertain credentials at their providers.
4. Where a repository already has private history, a new repository initialized from a reviewed clean source snapshot can provide a public starting point. Preserving history instead requires a separately reviewed rewrite of all affected refs, coordination with existing clone owners and verification of the rewritten history. A branch based on the old history still contains that history.
5. Run the documented offline tests and open the dashboard using the candidate's example configuration and an empty output directory. Preview the README and follow its local links. Verify both the staged tree and the actual distribution archive before publication.

Run `python scripts/check_publication.py` after staging the candidate. It scans the Git index for known sensitive paths and patterns. Review the reachable history and binary artifacts separately.

Read-only commands for inspecting the candidate locally include:

```sh
git status --short --ignored
git ls-files
git diff --cached --stat
git diff --cached --check
git log --all --name-status --oneline
git for-each-ref --format='%(refname)'
```

Keep local review output private when it includes sensitive filenames or historical material. [Installation and smoke test](../getting-started/installation.md) · [Contributing](https://github.com/franxi2953/droplogic-harness/blob/main/CONTRIBUTING.md) · [Handling an exposure](https://github.com/franxi2953/droplogic-harness/blob/main/SECURITY.md)
