# Container image

Each release publishes an image with everything a run needs, so a job pulls one image instead of installing uv, Node, the Claude Code CLI and gitleaks. Back to the [README](../README.md).

```text
ghcr.io/sissythem/tiered-review:<version>
ghcr.io/sissythem/tiered-review:latest
```

## What is in it

| Path | What |
| --- | --- |
| `/opt/tiered-review/venv` | The tool and its locked dependencies (`uv sync --locked --no-dev`), on Python 3.14 |
| `/opt/tiered-review/bin/claude` | The Claude Code CLI at the version [`.github/claude-code/package-lock.json`](../.github/claude-code/package-lock.json) pins |
| `/opt/tiered-review/bin/gitleaks` | gitleaks 8.30.1, checked against its release sha256 |
| `/opt/tiered-review/plugin` | The review [plugin](../plugin/README.md) |

It also has `git` and `bash`. Both bin directories are on `PATH`, and the environment already points the reviewer at them:

| Variable | Value |
| --- | --- |
| `TIERED_REVIEW_REVIEWER_PLUGIN_DIR` | `/opt/tiered-review/plugin` |
| `TIERED_REVIEW_REVIEWER_CLAUDE_BIN` | `/opt/tiered-review/bin/claude` |
| `TIERED_REVIEW_REVIEWER_GITLEAKS_BIN` | `/opt/tiered-review/bin/gitleaks` |

The entrypoint is `tiered-review`, and it runs as the non-root user `reviewer` (UID 1001). Base images are pinned by digest and kept current by Dependabot.

## Running it locally

Arguments go straight to `tiered-review`:

```bash
docker run --rm ghcr.io/sissythem/tiered-review:0.1.5 --version
```

To review a local checkout, mount it and pass the keys and tokens the command reads; [configuration](configuration.md) lists every variable. Run as your own user so git trusts the mounted repository, and give that user a writable `HOME` for Claude Code:

```bash
docker run --rm \
  --user "$(id -u):$(id -g)" -e HOME=/tmp \
  -v "$PWD:/work" -w /work \
  -e ANTHROPIC_API_KEY \
  ghcr.io/sissythem/tiered-review:0.1.5 \
  review --triage triage.json --workdir . --output review.json
```

`check-config` needs no keys:

```bash
docker run --rm -v "$PWD:/work:ro" -w /work \
  ghcr.io/sissythem/tiered-review:0.1.5 check-config --path src/auth/login.py
```

## In a GitHub Actions container job

The reusable workflow runs its `command`, `triage`, `review` and `post` jobs in the image, chosen by its `image` input; see [setup](setup.md). The image also works as any other job's `container:`. The runner replaces the entrypoint and runs each step with the image's `bash`, and `tiered-review`, `claude`, `gitleaks` and `git` are on `PATH`. UID 1001 matches the user on GitHub-hosted runners, so steps can write to the workspace.

```yaml
jobs:
  review:
    runs-on: ubuntu-latest
    container: ghcr.io/sissythem/tiered-review:0.1.5
    steps:
      - run: tiered-review --version
```

## Versions

The image version is the package version. Pushing a tag `vX.Y.Z` runs [`release.yml`](../.github/workflows/release.yml), which fails unless the tag matches `version` in `pyproject.toml`. So a release is: bump the version in a pull request, merge it, tag that commit and push the tag. The workflow pushes `:X.Y.Z` and `:latest` and creates a GitHub release with notes generated from the merged pull requests. The bump must also move the default of the `image` input in [`review.yml`](../.github/workflows/review.yml), so a workflow pinned to a release runs that release's image.

Pin a version, or better a digest, rather than `latest`.

## Verifying an image

Every published image carries an SBOM, a BuildKit provenance record, and, once the repository is public, a build provenance attestation signed through GitHub's OIDC identity (GitHub doesn't store attestations for private repositories on personal accounts). Check that an image was built by this repository's release workflow:

```bash
gh attestation verify oci://ghcr.io/sissythem/tiered-review:0.1.5 --repo sissythem/tiered-review
```

The OCI labels name the source repository, the commit (`org.opencontainers.image.revision`), the version and the licence:

```bash
docker inspect --format '{{json .Config.Labels}}' ghcr.io/sissythem/tiered-review:0.1.5
```

## Platforms

`linux/amd64` and `linux/arm64`. The Claude Code CLI and gitleaks both publish native binaries and checksums for each, and the arm64 half is built under emulation. CI builds and smoke-tests the amd64 image on every pull request.
