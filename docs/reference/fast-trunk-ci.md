# Fast Trunk CI

## Authority split

| Concern | Owner |
| --- | --- |
| Work / claim / review | Enact |
| Source history | Git |
| Source correctness | This repository CI (`ci-ok`) |
| Production artifact build | Sylphx Platform (once) |
| Deploy / health / rollback | Sylphx Platform |

## Landing a change

1. Open a pull request against `main`, including for documentation changes. Do not push directly to `main`.
2. Wait for `ci-ok` to pass on the latest PR commit, then add the PR to the merge queue. No approving review is required.
3. The queue runs CI again on the proposed merged result (`merge_group`). It squash-merges only after `ci-ok` passes there too.

## CI scope

The queue gate checks Go formatting and builds the code. Ready PRs also require the verification suite (`go test ./...`). Image builds run separately on `main`.
