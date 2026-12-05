import pytest

from tiered_review.core.lockfiles import (
    ChangeKind,
    LockfileSummary,
    classify,
    is_lockfile,
    summarise,
)
from tiered_review.core.models import ChangedFile, FileStatus


def _lockfile(path: str, patch: str | None) -> ChangedFile:
    return ChangedFile(path=path, status=FileStatus.MODIFIED, additions=1, deletions=1, patch=patch)


def _changes(path: str, patch: str) -> dict[str, tuple[str | None, str | None, ChangeKind]]:
    summary = summarise(_lockfile(path, patch))
    return {c.name: (c.before, c.after, c.kind) for c in summary.changes}


UV_LOCK = """\
@@ -10,7 +10,7 @@
 [[package]]
 name = "httpx"
-version = "0.27.2"
+version = "0.28.1"
 source = { registry = "https://pypi.org/simple" }
@@ -40,11 +40,6 @@
-[[package]]
-name = "sniffio"
-version = "1.3.1"
-source = { registry = "https://pypi.org/simple" }
-
 [[package]]
 name = "anyio"
"""

PACKAGE_LOCK = """\
@@ -100,7 +100,7 @@
     "node_modules/@types/node": {
-      "version": "20.11.0",
+      "version": "22.1.0",
       "dev": true,
@@ -200,3 +200,8 @@
+    "node_modules/left-pad": {
+      "version": "1.3.0",
+      "license": "WTFPL"
+    },
"""

YARN_LOCK = """\
@@ -5,6 +5,6 @@
 "@babel/core@^7.0.0":
-  version "7.24.0"
+  version "7.24.5"
   resolved "https://registry.yarnpkg.com/@babel/core/-/core-7.24.5.tgz"
 lodash@^4.17.0:
-  version "4.17.21"
+  version "4.17.20"
"""

PNPM_LOCK = """\
@@ -30,4 +30,4 @@
-  /vite@5.2.0:
+  /vite@6.0.1:
     resolution: {integrity: sha512-abc}
-  '@vitejs/plugin-react@4.2.1':
+  '@vitejs/plugin-react@4.3.0':
"""

GO_SUM = """\
@@ -1,4 +1,4 @@
-github.com/spf13/cobra v1.8.0 h1:abc=
-github.com/spf13/cobra v1.8.0/go.mod h1:def=
+github.com/spf13/cobra v1.8.1 h1:ghi=
+github.com/spf13/cobra v1.8.1/go.mod h1:jkl=
 golang.org/x/sys v0.20.0 h1:mno=
"""


def test_uv_lock_reports_upgrades_and_removals():
    assert _changes("uv.lock", UV_LOCK) == {
        "httpx": ("0.27.2", "0.28.1", ChangeKind.MINOR),
        "sniffio": ("1.3.1", None, ChangeKind.REMOVED),
    }


def test_package_lock_reports_scoped_upgrades_and_additions():
    assert _changes("web/package-lock.json", PACKAGE_LOCK) == {
        "@types/node": ("20.11.0", "22.1.0", ChangeKind.MAJOR),
        "left-pad": (None, "1.3.0", ChangeKind.ADDED),
    }


def test_yarn_lock_reports_patches_and_downgrades():
    assert _changes("yarn.lock", YARN_LOCK) == {
        "@babel/core": ("7.24.0", "7.24.5", ChangeKind.PATCH),
        "lodash": ("4.17.21", "4.17.20", ChangeKind.DOWNGRADE),
    }


def test_pnpm_lock_reads_versions_from_package_keys():
    assert _changes("pnpm-lock.yaml", PNPM_LOCK) == {
        "vite": ("5.2.0", "6.0.1", ChangeKind.MAJOR),
        "@vitejs/plugin-react": ("4.2.1", "4.3.0", ChangeKind.MINOR),
    }


def test_go_sum_counts_a_module_once_despite_its_go_mod_line():
    assert _changes("go.sum", GO_SUM) == {
        "github.com/spf13/cobra": ("v1.8.0", "v1.8.1", ChangeKind.PATCH),
    }


def test_a_lockfile_without_a_diff_is_flagged_rather_than_reported_as_unchanged():
    assert summarise(_lockfile("uv.lock", None)) == LockfileSummary(
        path="uv.lock", changes=(), diff_available=False
    )


def test_a_version_that_only_moved_within_the_file_is_not_a_change():
    moved = '@@ -1,4 +1,4 @@\n name = "idna"\n-version = "3.7"\n+version = "3.7"\n'

    assert summarise(_lockfile("uv.lock", moved)).changes == ()


def test_summarising_a_file_that_is_not_a_lockfile_fails_loudly():
    with pytest.raises(KeyError):
        summarise(_lockfile("requirements.txt", "+httpx==0.28.1"))


@pytest.mark.parametrize(
    ("path", "expected"),
    [("uv.lock", True), ("services/web/yarn.lock", True), ("pyproject.toml", False)],
)
def test_lockfiles_are_recognised_by_file_name(path: str, expected: bool):
    assert is_lockfile(path) is expected


@pytest.mark.parametrize(
    ("before", "after", "kind"),
    [
        ("1.2.3", "1.2.4", ChangeKind.PATCH),
        ("1.2.3", "1.3.0", ChangeKind.MINOR),
        ("1.2.3", "2.0.0", ChangeKind.MAJOR),
        ("v1.10.0", "v1.9.9", ChangeKind.DOWNGRADE),
        ("1.2.3", "1.2.4-rc.1", ChangeKind.OTHER),
        ("1.2.3, 2.0.0", "2.0.0", ChangeKind.OTHER),
        (None, "1.0.0", ChangeKind.ADDED),
        ("1.0.0", None, ChangeKind.REMOVED),
    ],
)
def test_classify(before: str | None, after: str | None, kind: ChangeKind):
    assert classify(before, after) is kind
