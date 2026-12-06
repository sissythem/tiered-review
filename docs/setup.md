# Setting up tiered-review on a repository

tiered-review runs as a reusable GitHub Actions workflow, [`review.yml`](../.github/workflows/review.yml). It needs a GitHub App to post as, two API keys, a small caller workflow and, optionally, a config file. Allow about twenty minutes. Back to the [README](../README.md).

## 1. Create a GitHub App

The App is the identity that comments, approves and merges. Using an App rather than `GITHUB_TOKEN` means its approval counts towards branch protection and its merges trigger other workflows.

1. Go to **Settings → Developer settings → GitHub Apps → New GitHub App** (under your organisation's settings for an organisation-owned repository).
2. Give it a name; its bot login will be `<app-slug>[bot]`. Any homepage URL will do.
3. Untick **Webhook → Active**. The workflow calls the App; nothing calls back.
4. Under **Repository permissions**, grant:

   | Permission    | Access         | Used to                                                        |
   | ------------- | -------------- | -------------------------------------------------------------- |
   | Checks        | Read and write | publish the check run, named by the `check-name` input         |
   | Contents      | Read-only      | (read and write for the `automerge` mode, which merges)        |
   | Metadata      | Read-only      | required by GitHub                                             |
   | Pull requests | Read and write | post the walkthrough and inline review, approve, set auto-merge |

5. Create the App, then **Install App** on the repository, choosing **Only select repositories**.
6. On the App's page, note the **Client ID** and generate a **private key**.
7. In the repository, under **Settings → Secrets and variables → Actions**, add:
   - `TIERED_REVIEW_APP_ID`: the Client ID (the numeric App ID works too);
   - `TIERED_REVIEW_APP_PRIVATE_KEY`: the whole `.pem` file, header and footer included.

The workflow mints a token for the current repository only, which lasts for the posting step.

## 2. Get the API keys

- **OpenRouter**, for the triage classifier (Jev): create a key at [openrouter.ai](https://openrouter.ai/settings/keys).
- **Anthropic**, for the Claude Code review: create a key in the [Anthropic Console](https://console.anthropic.com/settings/keys).

Use a dedicated key for each, with a spend limit. The review agent can read its own key, so a key that is cheap to rotate limits the damage if one leaks (see [security](security.md)). Store them as `TIERED_REVIEW_OPENROUTER_API_KEY` and `TIERED_REVIEW_ANTHROPIC_API_KEY`.

Leave headroom in both providers' rate limits for the reviews you expect at peak. A rate-limited classifier sends the pull request to the complex tier, and a rate-limited review leaves it to a human until someone comments `@tiered-review review` (see [rate limits](architecture.md#rate-limits)).

## 3. Add the workflow and the config

Add `.github/workflows/tiered-review.yml`:

```yaml
name: tiered-review

on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review]
  # For `@tiered-review` comment commands; drop it to turn them off.
  issue_comment:
    types: [created]

permissions: {}

jobs:
  tiered-review:
    # Pin to a full commit SHA. Its jobs run in the image of the same release.
    uses: sissythem/tiered-review/.github/workflows/review.yml@<commit-sha> # <version>
    permissions:
      contents: read
      pull-requests: read
      checks: read
      # Only while the image is private.
      packages: read
    secrets:
      openrouter-api-key: ${{ secrets.TIERED_REVIEW_OPENROUTER_API_KEY }}
      anthropic-api-key: ${{ secrets.TIERED_REVIEW_ANTHROPIC_API_KEY }}
      app-id: ${{ secrets.TIERED_REVIEW_APP_ID }}
      app-private-key: ${{ secrets.TIERED_REVIEW_APP_PRIVATE_KEY }}
```

The workflow takes two optional inputs: `check-name` (default `tiered-review`) and `image`, the [container image](container.md) its jobs run in. The default is the image of the release the workflow belongs to, so nothing is installed during a run; pass a digest to pin it harder.

Calling it from another repository needs this one to be public, or a private repository whose **Settings → Actions → Access** allows it. While the image is private, the caller also needs `packages: read`, and the package's **Manage Actions access** must list the calling repository.

It runs only for pull requests from branches of the same repository. A fork's pull request gets no secrets, and running a fork's code next to them would be unsafe, so forks are skipped.

This repository's own caller is the same, with a local `uses:` and an `if: vars.TIERED_REVIEW_ENABLED == 'true'` guard, so it stays off until the secrets exist. Set that variable once they do.

Then add `.github/tiered-review.yml` and start in `shadow` mode, which posts nothing on the pull request:

```yaml
version: 1
mode: shadow
```

Every field is described in [configuration](configuration.md), and what each job holds in [architecture](architecture.md). The file is read from the base branch, so it takes effect once merged.

## 4. Optional repository settings

- **Settings → General → Allow auto-merge**: needed for the `automerge` mode.
- **Make `tiered-review` a required check** in a branch ruleset, so a pull request cannot merge before the review is in.
- **Dismiss stale pull request approvals when new commits are pushed**, in the same ruleset. The tool dismisses its own approval when it no longer holds, and this catches the gap between a push and the next run.

## 5. Raise the mode

Change `mode` in `.github/tiered-review.yml` one step at a time, watching a few pull requests at each:

1. **`shadow`**: triage and the would-be outcome go to the job summary and artefacts. Check the tiers look right.
2. **`comment`**: also posts the walkthrough and inline findings. Check the findings are worth reading.
3. **`approve`**: may also approve pull requests it finds nothing wrong with.
4. **`automerge`**: may also enable auto-merge on simple pull requests. Needs **Allow auto-merge** and the App's contents permission set to read and write.

Complex pull requests are never auto-merged, in any mode.

## 6. Comment commands

Maintainers can steer the tool from a pull request comment whose first line starts with `@tiered-review`:

| Comment                      | Effect                                                               |
| ---------------------------- | -------------------------------------------------------------------- |
| `@tiered-review review`      | review now, covering the changes since the last review               |
| `@tiered-review full review` | review the whole pull request again                                  |
| `@tiered-review pause`       | add the `tiered-review:skip` label, so later pushes are not reviewed |
| `@tiered-review resume`      | remove that label and review                                         |
| `@tiered-review help`        | reply with this list; so does any other word after the mention       |

The `issue_comment` trigger in the caller above turns them on; nothing else changes. GitHub runs comment events from the caller on the default branch.

- Only people whose association with the repository is owner, member or collaborator can command, and comments by bots are ignored.
- The tool acknowledges a command with an 👀 reaction and replies as the App, which needs no permission beyond those in step 1.
- The comment's text reaches the tool only through the event file, never a shell.
- The same-repository rule still holds: for a comment, the workflow looks up the pull request's head repository and skips forks, or any pull request it cannot look up.
