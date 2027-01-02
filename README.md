# continuous-release

Reusable GitHub Actions workflows that release a project every week, with no hand-made version number.

All work goes to `main`.
Once a week, a run reads the commits since the last release, picks the next version, writes the changelog, and releases.
Users who need stability stay on a long-term support (LTS) branch, which gets patches for six months.

## How it works

| Branch | Holds | Releases |
| --- | --- | --- |
| `main` | all new work | each week, when a commit asks for a release |
| `release/X.Y.x` | one LTS minor | each week, patches only |

The commit types decide the version:

| Commit | Release |
| --- | --- |
| `feat` | minor |
| `fix`, `perf`, `revert`, `build` | patch |
| `!` after the type, or a `BREAKING CHANGE:` footer | major (a minor before 1.0.0) |
| `chore`, `ci`, `docs`, `refactor`, `style`, `test` | none |

A change that `git revert` takes back before the release does not count, and its revert counts as a patch.
Keep the subject and the line `This reverts commit <sha>.` that git writes, because the tool reads them.

For each branch that has something to release, a run does these steps:

1. Create the LTS branch, when one is due.
2. Write the version and the changelog in a pull request, and wait for CI.
3. Merge the pull request, make a draft GitHub release, and push the tag `vX.Y.Z`.
4. Wait for the publish workflow of the project, which starts from the tag.
5. Publish the GitHub release.

A run that stops in the middle does no harm.
Once the version pull request is open, the next run continues the same version. Before that, it plans again.
A run closes that pull request and plans again when it conflicts, when its CI did not pass, or when you ask for another version.

A run creates an LTS branch from the last release of `main` in two cases: once in each calendar quarter, as soon as the current minor has no LTS branch, and before a new major.
The tag `lts/X.Y` records the start of the support time.
From then on, `main` moves to the next minor, so both branches can never make the same version.
After the support time, the branch gets one last release if it needs one, and the run deletes it. The tags stay.
No LTS branch is created before 1.0.0.

## Set up a project

### 1. Create the GitHub App

A tag from the default workflow token starts no other workflow, so the release needs an app.
Create one GitHub App with these repository permissions, and install it on the project:

| Permission | Access |
| --- | --- |
| Contents | read and write |
| Issues | read and write |
| Pull requests | read and write |
| Workflows | read and write |
| Actions | read |
| Checks | read |

Store the client ID as the variable `CR_APP_CLIENT_ID`, and the private key as the secret `CR_APP_PRIVATE_KEY`.

Each person who can push a branch can read a repo secret with a workflow on that branch.
When other people can push to the project, keep the key in a deployment environment:

1. Create an environment, such as `continuous-release`, and let only the branch `main` deploy to it.
2. Store `CR_APP_PRIVATE_KEY` as a secret of that environment, and not as a repo secret.
3. In the weekly workflow below, add the input `environment: continuous-release`, and remove the `secrets` block.

### 2. Change the repo settings

- Allow merge commits, and turn off squash and rebase merges. The version commit must stay in the history of the branch.
- Protect `main` and `release/*`, and make CI a required check. Let the app merge its pull request with no review.
- Turn off "Require branches to be up to date before merging". `main` can move while the version pull request waits for CI.
- Do not require signed commits. That rule is not supported yet, because the version commit has no signature.
- Let only the app push to `continuous-release/*`, `release/*`, `v*` tags, and `lts/*` tags. The app merges the pull request from `continuous-release/<branch>` with no review, so a person who can push there can change `main`.

The app needs a bypass for a rule that stops it from creating or deleting a `release/*` branch.

### 3. Add the configuration

Create `.github/continuous-release.toml` on `main`. The file on `main` applies to each LTS branch too.

```toml
ci_workflow = "ci.yml"
publish_workflow = "publish.yml"
version_files = ["Cargo.toml", "Cargo.lock"]
```

| Key | Default | Meaning |
| --- | --- | --- |
| `ci_workflow` | required | The file name of the CI workflow. It must pass before a release. |
| `publish_workflow` | none | The file name of the workflow that starts from the tag. The GitHub release stays a draft until it passes. |
| `version_files` | `[]` | The files that hold the version: `Cargo.toml`, `Cargo.lock`, `pyproject.toml`, `uv.lock`, or `VERSION`, in any folder. |
| `prepare` | none | A script that runs before the version commit, for each other file. It gets `NEW_VERSION` and `OLD_VERSION`, and its environment holds no token. |
| `lts_months` | `6` | The support time of an LTS branch, in months. |
| `summary` | `false` | Reserved for a prose summary of each release. It has no effect yet. |

The `prepare` script runs in its own job, which holds no app token. That job sends the whole version commit to the release job as a patch. The script can change each file of the commit, also a workflow, so review a change to it like a change to a workflow. The jobs of one run share their artifacts, so the script of each released branch can also change the patch of another branch.
The publish workflow can add files to the draft, but it must not publish the release itself.

`version_files` changes the version of the package only.
When a workspace names its own packages with a version, change those lines in the `prepare` script.

The CI workflow must run on a push to `main` and to `release/**`, and on each pull request:

```yaml
on:
  push:
    branches: [main, "release/**"]
  pull_request:
```

Do not let a newer push cancel the CI run of an older push to `main`, because a release waits for that run.

### 4. Add the weekly workflow

Create `.github/workflows/weekly.yml`. Replace `<sha>` with the full commit SHA of a release of this repo.

```yaml
name: Weekly release

on:
  schedule:
    - cron: "0 15 * * 2"
  workflow_dispatch:
    inputs:
      branch:
        description: "The branch to release: all, main, or release/X.Y.x"
        type: string
        default: all
      dry-run:
        description: Show the plan in the job summary, and write nothing
        type: boolean
        default: false
      version:
        description: The version to release from main. Empty lets the commits decide
        type: string
        default: ""

permissions: {}

jobs:
  release:
    permissions:
      actions: read
      contents: read
      issues: write
    uses: phaedrus1992/continuous-release/.github/workflows/release.yml@<sha>
    with:
      branch: ${{ inputs.branch || 'all' }}
      dry-run: ${{ inputs.dry-run || false }}
      version: ${{ inputs.version || '' }}
      app-client-id: ${{ vars.CR_APP_CLIENT_ID }}
    secrets:
      app-private-key: ${{ secrets.CR_APP_PRIVATE_KEY }}
```

### 5. Check the commit messages

A commit with a message that the tool cannot read is not in the changelog. The plan in the job summary names such commits.
Add this job to the CI workflow, and make it a required check:

```yaml
jobs:
  messages:
    permissions:
      contents: read
    uses: phaedrus1992/continuous-release/.github/workflows/commit-messages.yml@<sha>
```

### 6. Make the first release

A project with no `vX.Y.Z` tag gets a notice and no release. Start the first release by hand:

```sh
gh workflow run weekly.yml -f dry-run=true -f version=0.1.0
gh workflow run weekly.yml -f version=0.1.0
```

The first command shows the plan in the job summary, and writes nothing. The second one releases.

## Start a run by hand

| Input | Effect |
| --- | --- |
| `branch` | Release one branch, or `all`. |
| `dry-run` | Show the plan in the job summary, and write nothing. |
| `version` | Release this version from `main`, such as `1.0.0`. It must be higher than the last release. |

## Pause the releases

Set the repo variable `RELEASES_PAUSED` to `true`. The scheduled run then does nothing. A manual run still works.

## When a release fails

A failed run opens an issue with the title `Release of <branch> failed` and the label `release-alert`, or adds a comment to the open one.
The next good run closes it.
Correct the problem, then start the workflow again, or wait for the next week.

| The alert says | What to do |
| --- | --- |
| CI failed on the head of the branch | Correct the branch. |
| CI failed on the pull request | Correct the branch. The next run closes the pull request and starts again. |
| Someone merged the pull request, but CI did not pass | Correct the branch. The next run makes a new version commit, with the same version or a higher one. To release the merged commit as it is, push the tag `vX.Y.Z` on it by hand. |
| CI has no run | Check that the CI workflow runs on a push to the branch and on a pull request. |
| A required check or review is missing | Look at the pull request. Let the app merge with no review, or close the pull request to start again. |
| The branch does not contain the version commit | Turn off squash and rebase merges. Merge the version commit into the branch with a merge commit. |
| The publish workflow failed on the tag | Run the failed workflow again on the same tag, then start a run. To give up on that version, publish its draft by hand. |
| An LTS branch accepts a patch only | Revert the feature or the breaking change on the LTS branch. |
| The tag `lts/X.Y` does not exist | Create the tag as the alert says. |
| The branch holds changes after its support time | Start a run. It releases them, then deletes the branch. |
| The branch holds commits with messages that are not readable | Delete the branch by hand, or add a commit of a releasing type to release them. |
| CI was cancelled | Start that CI run again, then start a run. |
| The pull request is gone | Someone closed it during the run. Start a run to start again. |
| Origin has no such branch | Create the LTS branch again from its last release tag, or delete its `lts/X.Y` tag to end the support, and close its alert issue by hand. |
| The app did not push the head commit of the pull request | Look at that commit. Then close the pull request, and delete its branch. |
| A release has no version pull request of this app | Delete the branch that the alert names, or publish the draft by hand. |
| A workflow did not end in time | Look at that run. Start a run after it ends. |
| The release job failed outside a release step | Look at the log. When no app token was made, check the client ID, the private key, and that the app is installed on the repo. |

## Mark only the highest version as latest

A publish workflow can move a mark, such as the `latest` tag of a container image.
An LTS patch must not take that mark from a newer release.
This action compares the tag with each release tag of the repo:

```yaml
steps:
  - uses: actions/checkout@<sha>
  - id: version
    uses: phaedrus1992/continuous-release/actions/highest-version@<sha>
    with:
      tag: ${{ github.ref_name }}
  - if: steps.version.outputs.highest == 'true'
    run: ./move-latest.sh
```

## Limits

- It works on GitHub.com only.
- The default branch must be `main`.
- git-cliff cannot read a repo in the SHA-256 object format.
- It makes no pre-releases.

## Development

The tool is a Python package with one command, `cr`.
Install [uv](https://docs.astral.sh/uv/), then run:

```sh
uv sync
prek install
uv run pytest -q
uv run cr --help
```

## License

[Apache-2.0](LICENSE)
